from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class ReplicaCreationTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.primary = root / "run"
        self.copy = root / "vault" / "snapshot"
        self.copy.parent.mkdir()
        self.evidence = dict(status="matched", buildSha256="1"*64, sourceSha256="2"*64,
                             logSha256="3"*64, matchedSpans=1, mismatchedSpans=0,
                             rejectedBatches=0, conflictingSpans=0,
                             traces=[dict(traceSha256="4"*64, spanCount=1,
                                          startUnixNano="2", endUnixNano="3")])
        source = root / "collection"
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                              evidence=self.evidence)).encode()
        source.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()
        self.digest = FlowStore(self.primary).save(source, self.pin)
        self.original = self.primary.read_bytes()

    def create(self):
        return FlowStore(self.primary).create_replica(self.copy, self.digest, self.pin)

    def test_independent_private_copy_retry_and_restore(self):
        self.assertEqual(dict(status="created", storeSha256=self.digest), self.create())
        self.assertFalse(self.copy.samefile(self.primary))
        self.assertEqual(0o600, stat.S_IMODE(self.copy.stat().st_mode))
        self.assertEqual(self.original, self.copy.read_bytes())
        before = self.copy.stat()
        self.assertEqual(dict(status="reused", storeSha256=self.digest), self.create())
        self.assertEqual(before.st_ino, self.copy.stat().st_ino)
        self.assertEqual(before.st_mtime_ns, self.copy.stat().st_mtime_ns)
        self.primary.unlink()
        restored = FlowStore(self.primary).load_with_replica(self.copy, self.digest, self.pin)
        self.assertEqual(dict(status="restored", source="replica", primaryFailure="missing",
                              evidence=self.evidence), restored)

    def test_other_version_and_aliases_are_not_valid_backups(self):
        old = self.original.replace(b"1"*64, b"9"*64)
        self.copy.write_bytes(old)
        self.copy.chmod(0o600)
        self.assertEqual(dict(status="conflict", reason="digest_mismatch"), self.create())
        self.assertEqual(old, self.copy.read_bytes())
        self.copy.unlink()
        self.copy.symlink_to(self.primary.absolute())
        self.assertEqual(dict(status="conflict", reason="restricted"), self.create())
        self.copy.unlink()
        os.link(self.primary, self.copy)
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(self.original, self.primary.read_bytes())

    def test_bad_primary_cannot_reuse_a_preexisting_backup(self):
        self.create()
        with self.assertRaises(ValueError):
            FlowStore(self.primary).create_replica(self.copy, self.digest, "0"*64)
        self.primary.chmod(0o644)
        with self.assertRaises(ValueError):
            self.create()
        self.primary.chmod(0o600)
        self.primary.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(b"broken", self.primary.read_bytes())
        self.primary.unlink()
        with self.assertRaises(FileNotFoundError):
            self.create()
        self.assertEqual(self.original, self.copy.read_bytes())

    def test_interrupted_publication_cleans_up_and_allows_retry(self):
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", return_value=1):
            with self.assertRaises(OSError):
                self.create()
        self.assertEqual([], list(self.copy.parent.iterdir()))
        with patch("jjamtong.tools.evidence_web.flow_store.os.link", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.create()
        self.assertEqual([], list(self.copy.parent.iterdir()))
        self.assertEqual(self.original, self.primary.read_bytes())
        self.assertEqual("created", self.create()["status"])
