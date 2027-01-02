import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.community_capture_archive_lab import ArchiveError, archive_segment


_LINE = b'{"resource":{},"scopeSpans":[{"spans":[{"name":"synthetic"}]}]}\n'


@unittest.skipUnless(os.name == "posix", "archive lab requires POSIX file operations")
class ArchiveConsumerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.capture = self.scratch / "capture"
        self.archive = self.scratch / "archive"
        self.capture.mkdir()
        self.archive.mkdir()
        self.state_path = self.capture / "capture-state.json"
        self.state = {"schema": "jjamtong.local-log-capture.v1", "modules": {}}
        self.module = "billing-writer"
        self.path = "billing-writer-resource-spans-000008.jsonl"
        self.source, self.record = self.add_segment(self.module, self.path, _LINE)
        self.digest = hashlib.sha256(_LINE).hexdigest()

    def add_segment(self, module, path, content):
        source = self.capture / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)
        info = source.stat()
        stamp = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        record = {"path": path, "kind": "active", "pendingSpans": 0, "confirmed": True,
                  "acknowledged": True, "appendPending": False,
                  "acknowledgedStat": stamp,
                  "ingestProof": {"stat": stamp.copy(), "sha256": hashlib.sha256(content).hexdigest()}}
        self.state["modules"].setdefault(module, {"segments": []})["segments"].append(record)
        self.write_state()
        return source, record

    def write_state(self):
        self.state_path.write_text(json.dumps(self.state), encoding="utf-8")

    def archive_one(self, **overrides):
        options = {"module": self.module, "segment_path": self.path,
                   "expected_sha256": self.digest, "max_bytes": len(_LINE)}
        options.update(overrides)
        return archive_segment(self.capture, self.archive, **options)

    def assert_rejected(self, reason, **options):
        original_state = self.state_path.read_bytes() if self.state_path.exists() else None
        original_source = self.source.read_bytes()
        with self.assertRaisesRegex(ArchiveError, f"^{reason}$"):
            self.archive_one(**options)
        self.assertEqual(original_source, self.source.read_bytes())
        if original_state is not None:
            self.assertEqual(original_state, self.state_path.read_bytes())
        self.assertEqual([], list(self.archive.iterdir()))

    def test_confirmed_checkpoint_without_ingest_proof_cannot_authorize_archive(self):
        del self.record["ingestProof"]
        self.write_state()
        self.assert_rejected("SEGMENT_NOT_CONFIRMED")
        self.record["acknowledgedStat"].pop()
        self.write_state()
        self.assert_rejected("SEGMENT_NOT_CONFIRMED")

    def test_consumer_reads_verified_copies_for_two_module_layouts(self):
        path = "shards/partition-7/retired-stream.ndjson"
        content = _LINE * 1400
        other, record = self.add_segment("search-index", path, content)
        record["kind"] = "legacy"
        del record["appendPending"]  # Legacy confirmed records may omit this flag.
        self.write_state()
        before = self.state_path.read_bytes()

        for module, relative_path, source, payload in (
            (self.module, self.path, self.source, _LINE),
            ("search-index", path, other, content),
        ):
            with self.subTest(module=module):
                digest = hashlib.sha256(payload).hexdigest()
                receipt = self.archive_one(module=module, segment_path=relative_path,
                                           expected_sha256=digest, max_bytes=len(payload))
                published = self.archive / receipt["path"]
                actual = published.read_bytes()
                self.assertEqual({"status": "VERIFIED", "path": relative_path,
                                  "sourceSha256": digest, "sourceBytes": len(payload),
                                  "archiveSha256": hashlib.sha256(actual).hexdigest(),
                                  "archiveBytes": len(actual)}, receipt)
                self.assertEqual(payload, actual)
                self.assertEqual(payload, source.read_bytes())
                self.assertFalse(source.samefile(published))
                print(json.dumps(receipt, sort_keys=True))

        self.assertEqual(before, self.state_path.read_bytes())
        self.assertEqual([], list(self.archive.glob(".pending-*")))

    def test_same_size_change_with_restored_mtime_fails_the_recorded_hash(self):
        original_stat = self.source.stat()
        self.source.write_bytes(_LINE.replace(b"synthetic", b"different"))
        os.utime(self.source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        self.assertEqual(len(_LINE), self.source.stat().st_size)
        self.assertEqual(original_stat.st_mtime_ns, self.source.stat().st_mtime_ns)
        self.assert_rejected("SOURCE_CHANGED")

    def test_replacement_with_identical_bytes_fails_the_confirmed_identity(self):
        replacement = self.scratch / "replacement"
        replacement.write_bytes(_LINE)
        replacement.replace(self.source)
        self.assert_rejected("SOURCE_CHANGED")

    def test_requires_complete_confirmation_for_the_selected_module_and_path(self):
        original = self.record.copy()
        for changes in ({"confirmed": False}, {"acknowledged": False}, {"acknowledged": 1},
                        {"pendingSpans": None}, {"pendingSpans": False}, {"pendingSpans": 2},
                        {"appendPending": True}, {"backlog": {"remainingBytes": 4}},
                        {"acknowledgedStat": original["acknowledgedStat"][:3]}):
            with self.subTest(changes=changes):
                self.record.clear()
                self.record.update(original, **changes)
                self.write_state()
                self.assert_rejected("SEGMENT_NOT_CONFIRMED")
        self.record.clear()
        self.record.update(original)
        self.write_state()
        self.assert_rejected("SEGMENT_NOT_CONFIRMED", module="absent-module")
        self.state["modules"][self.module]["segments"].append(original)
        self.write_state()
        self.assert_rejected("SEGMENT_NOT_CONFIRMED")

    def test_missing_or_malformed_evidence_cannot_publish(self):
        self.assert_rejected("EXPECTED_SHA256_INVALID", expected_sha256=None)
        duplicate_flag = json.dumps(self.state).replace('"confirmed": true',
                                                        '"confirmed": false, "confirmed": true')
        self.state_path.write_text(duplicate_flag, encoding="utf-8")
        self.assert_rejected("CAPTURE_STATE_INVALID")
        self.state_path.write_text('{"schema":"other","modules":{}}', encoding="utf-8")
        self.assert_rejected("CAPTURE_STATE_INVALID")
        self.state_path.unlink()
        self.assert_rejected("CAPTURE_STATE_UNAVAILABLE")

    def test_rejects_traversal_and_symlinked_input_components(self):
        self.assert_rejected("UNSAFE_PATH", segment_path="../" + self.path)
        self.assert_rejected("UNSAFE_PATH", segment_path=str(self.source))
        external = self.scratch / "external"
        external.mkdir()
        raw = external / "remote.ndjson"
        raw.write_bytes(_LINE)
        (self.capture / "leaf.ndjson").symlink_to(raw)
        (self.capture / "moved").symlink_to(external, target_is_directory=True)
        info = raw.stat()
        for path in ("leaf.ndjson", "moved/remote.ndjson"):
            with self.subTest(path=path):
                stamp = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
                self.record.update(path=path, acknowledgedStat=stamp)
                self.record["ingestProof"]["stat"] = stamp.copy()
                self.write_state()
                self.assert_rejected("UNSAFE_PATH", segment_path=path)
        self.assertEqual(_LINE, raw.read_bytes())

    def test_rejects_archive_directory_symlink_without_writing_to_its_target(self):
        path = "nested/records/chunk.ndjson"
        self.add_segment(self.module, path, _LINE)
        link = self.archive / "nested"
        link.symlink_to(self.capture / "nested", target_is_directory=True)
        before = self.state_path.read_bytes()
        with self.assertRaisesRegex(ArchiveError, "^UNSAFE_PATH$"):
            self.archive_one(segment_path=path)
        self.assertEqual([link], list(self.archive.iterdir()))
        self.assertEqual(_LINE, (self.capture / path).read_bytes())
        self.assertEqual(before, self.state_path.read_bytes())

    def test_existing_archive_and_overlapping_roots_are_preserved(self):
        with self.assertRaisesRegex(ArchiveError, "^ROOTS_OVERLAP$"):
            archive_segment(self.capture, self.capture, module=self.module, segment_path=self.path,
                            expected_sha256=self.digest, max_bytes=len(_LINE))
        destination = self.archive / self.path
        destination.symlink_to(self.source)
        with self.assertRaisesRegex(ArchiveError, "^ARCHIVE_EXISTS$"):
            self.archive_one()
        self.assertTrue(destination.is_symlink())
        self.assertEqual(_LINE, self.source.read_bytes())
        destination.unlink()
        destination.write_bytes(b"previous copy")
        with self.assertRaisesRegex(ArchiveError, "^ARCHIVE_EXISTS$"):
            self.archive_one()
        self.assertEqual(b"previous copy", destination.read_bytes())
        self.assertEqual([destination], list(self.archive.iterdir()))

    def test_enforces_byte_budget_before_staging_and_when_source_grows(self):
        self.assert_rejected("ARCHIVE_LIMIT_INVALID", max_bytes=True)
        self.assert_rejected("ARCHIVE_LIMIT_EXCEEDED", max_bytes=len(_LINE) - 1)
        payload = _LINE * 1400
        source, _ = self.add_segment(self.module, "another-block.jsonl", payload)
        before = self.state_path.read_bytes()
        original_open, original_unlink = os.open, os.unlink
        staged_sizes = []

        def append_at_staging(path, flags, mode=0o777, *, dir_fd=None):
            if str(path).startswith(".pending-"):
                with source.open("ab") as stream:
                    stream.write(_LINE)
            return original_open(path, flags, mode, dir_fd=dir_fd)

        def record_staged_size(path, *, dir_fd=None):
            if str(path).startswith(".pending-"):
                staged_sizes.append(os.stat(path, dir_fd=dir_fd).st_size)
            original_unlink(path, dir_fd=dir_fd)

        with patch("os.open", side_effect=append_at_staging), patch("os.unlink", side_effect=record_staged_size):
            with self.assertRaisesRegex(ArchiveError, "^SOURCE_CHANGED$"):
                self.archive_one(segment_path=source.name, expected_sha256=hashlib.sha256(payload).hexdigest(),
                                 max_bytes=len(payload))
        self.assertEqual(1, len(staged_sizes))
        self.assertGreater(staged_sizes[0], 0)
        self.assertLessEqual(staged_sizes[0], len(payload))
        self.assertEqual(payload + _LINE, source.read_bytes())
        self.assertEqual(before, self.state_path.read_bytes())
        self.assertEqual([], list(self.archive.iterdir()))

    def test_rechecks_staged_bytes_and_can_retry_after_io_failure(self):
        for corrupt in (lambda fd: os.pwrite(fd, b"x", 0), lambda fd: os.ftruncate(fd, 1)):
            with self.subTest(corrupt=corrupt), patch("os.fsync", side_effect=corrupt):
                self.assert_rejected("ARCHIVE_VERIFICATION_FAILED")
        with patch("os.fsync", side_effect=OSError(errno.EIO, "synthetic I/O failure")):
            self.assert_rejected("ARCHIVE_IO_ERROR")
        self.assertEqual("VERIFIED", self.archive_one()["status"])
        self.assertEqual([self.archive / self.path], list(self.archive.iterdir()))

    def test_capture_checkpoint_change_during_copy_prevents_publication(self):
        fsync = os.fsync

        def invalidate(fd):
            fsync(fd)
            self.record["appendPending"] = True
            checkpoint = self.capture / "replacement-state.json"
            checkpoint.write_text(json.dumps(self.state), encoding="utf-8")
            checkpoint.replace(self.state_path)

        with patch("os.fsync", side_effect=invalidate):
            with self.assertRaisesRegex(ArchiveError, "^CAPTURE_STATE_CHANGED$"):
                self.archive_one()
        self.assertEqual(self.state, json.loads(self.state_path.read_bytes()))
        self.assertEqual(_LINE, self.source.read_bytes())
        self.assertEqual([], list(self.archive.iterdir()))
