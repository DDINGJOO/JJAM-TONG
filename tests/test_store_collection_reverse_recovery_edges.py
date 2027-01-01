"""Replay adverse reverse recoveries with Python stdlib and temporary files.

Run ``python3 -B -m unittest -v tests.test_store_collection_reverse_recovery_edges``.
The readback cases move real files and directories while calling FlowStore.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
import errno
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web import collection_restore
from jjamtong.tools.evidence_web.collection_restore import CollectionRestoreAccess
from jjamtong.tools.evidence_web.flow_store import FlowStore

from tests.test_store_collection_reverse_recovery import RecoveryWorkspace, _compact, _digest


class CollectionReverseRecoveryEdgesTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.case = RecoveryWorkspace(self.root, nested=True)
        self.scratch = self.root / "scratch"
        self.scratch.mkdir(mode=0o700)
        tempdir = patch.object(tempfile, "tempdir", str(self.scratch))
        tempdir.start()
        self.addCleanup(tempdir.stop)

    def assert_unpublished(self):
        self.assertEqual(list(self.case.target.parent.iterdir()), [])
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertFalse(self.case.original.exists())

    def test_independent_read_and_write_grants_are_required_before_any_read(self):
        case = self.case
        store = (case.store, case.store_pin)
        receipt = (case.receipt, case.receipt_pin)
        write = (case.original, case.target, case.collection_pin)
        controls = (None, CollectionRestoreAccess(reads={store, receipt}),
                    CollectionRestoreAccess(reads={store}, writes={write}),
                    CollectionRestoreAccess(reads={receipt}, writes={write}),
                    CollectionRestoreAccess(reads={store, receipt},
                                            writes={(case.original, case.target.with_name("other"),
                                                     case.collection_pin)}))
        with patch.object(collection_restore, "_file_bytes", side_effect=AssertionError):
            for access in controls:
                self.assertEqual(case.call(access=access), {"status": "restricted"})
        self.assert_unpublished()

    def test_path_only_grant_cannot_publish_in_the_ancestor_revocation_window(self):
        case = self.case
        ancestor = case.target.parent.parent
        before = ancestor.stat().st_mode & 0o777
        try:
            with self.before_native_rename(lambda: ancestor.chmod(0o600)):
                result = case.call(destination_grant=None)
        finally:
            ancestor.chmod(before)
        self.assert_unpublished()
        self.assertEqual(result, {"status": "unsupported"})
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_destination_grant_requires_exact_object_and_basename(self):
        case = self.case
        unrelated = self.root / "other output"
        unrelated.mkdir(mode=0o700)
        with case.destination_grant(directory=unrelated) as wrong_directory:
            self.assertEqual(case.call(destination_grant=wrong_directory), {"status": "restricted"})
            self.assertEqual(case.call(read=True, destination_grant=wrong_directory),
                             {"status": "restricted"})
        with case.destination_grant(leaf="other.json") as wrong_leaf:
            self.assertEqual(case.call(destination_grant=wrong_leaf), {"status": "restricted"})
        with case.destination_grant() as closed:
            pass
        self.assertEqual(case.call(destination_grant=closed), {"status": "restricted"})
        self.assert_unpublished()
        self.assertEqual(list(unrelated.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_replaced_path_cannot_inherit_a_previous_directory_grant(self):
        case = self.case
        parent = case.target.parent
        moved = self.root / "former destination"
        with case.destination_grant() as grant:
            parent.rename(moved)
            parent.mkdir(mode=0o700)
            self.assertEqual(case.call(destination_grant=grant), {"status": "restricted"})
        self.assert_unpublished()
        self.assertEqual(list(moved.iterdir()), [])

    def test_missing_changed_unreadable_and_oversized_archives(self):
        case = self.case
        for kind, path, raw in (("receipt", case.receipt, case.receipt_raw),
                                ("store", case.store, case.store_raw)):
            with self.subTest(kind=kind):
                path.unlink()
                self.assertEqual(case.call(), {"status": f"{kind}-missing"})
                path.write_bytes(raw + b" ")
                path.chmod(0o600)
                self.assertEqual(case.call(), {"status": f"{kind}-mismatch"})
                path.write_bytes(raw)
                path.chmod(0o640)
                self.assertEqual(case.call(), {"status": "restricted"})
                path.chmod(0o600)
                os.truncate(path, 512 * 1024 + 1)
                self.assertEqual(case.call(), {"status": f"{kind}-invalid"})
                path.write_bytes(raw)
                self.assert_unpublished()
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_open_original_fd_is_never_read_as_either_archive(self):
        case = self.case
        case.original.parent.mkdir(mode=0o700)
        case.original.write_bytes(case.raw)
        case.original.chmod(0o600)
        with case.original.open("rb", buffering=0) as original:
            alias = Path("/dev/fd") / str(original.fileno())
            if not alias.exists():
                self.skipTest("no live file descriptor namespace")
            for archive in ("receipt", "store"):
                store = case.store if archive == "receipt" else alias
                receipt = alias if archive == "receipt" else case.receipt
                access = CollectionRestoreAccess(reads={(store, case.store_pin),
                                                        (receipt, case.receipt_pin)},
                                                 writes={(case.original, case.target,
                                                          case.collection_pin)})
                with case.destination_grant() as grant:
                    for action in (FlowStore(store).restore_collection,
                                   FlowStore(store).read_collection_restore):
                        with self.subTest(archive=archive, action=action.__name__):
                            original.seek(7)
                            result = action(receipt, case.target, case.collection_pin, case.store_pin,
                                            case.receipt_pin, original=case.original, access=access,
                                            destination_grant=grant)
                            self.assertEqual(original.tell(), 7)
                            self.assertIn(result, ({"status": "restricted"},
                                                   {"status": f"{archive}-unavailable"}))
        self.assertEqual(case.original.read_bytes(), case.raw)
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)
        self.assertEqual(list(case.target.parent.iterdir()), [])
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_rejects_wrong_independent_pins_and_inconsistent_pinned_formats(self):
        case = self.case
        case.receipt_pin = "f" * 64
        self.assertEqual(case.call(), {"status": "receipt-mismatch"})
        original = json.loads(case.receipt_raw)
        controls = (dict(original, schema="jjamtong.collection-recovery.v2"),
                    dict(original, collectionSha256="0" * 64),
                    {"schema": original["schema"], "collectionSha256": case.collection_pin})
        for document in controls:
            raw = _compact(document)
            case.receipt.write_bytes(raw)
            case.receipt_pin = _digest(raw)
            self.assertEqual(case.call(), {"status": "receipt-mismatch"})
        stored = json.loads(case.store_raw)
        for raw in (_compact(dict(stored, schema="jjamtong.flow.v2")),
                    _compact(dict(stored, previous="a" * 64)),
                    json.dumps(stored, indent=2).encode()):
            case.store.write_bytes(raw)
            case.store_pin = _digest(raw)
            completion = _compact(dict(original, storeSha256=case.store_pin))
            case.receipt.write_bytes(completion)
            case.receipt_pin = _digest(completion)
            self.assertEqual(case.call(), {"status": "store-invalid"})
            self.assertEqual(case.store.read_bytes(), raw)
            self.assertEqual(case.receipt.read_bytes(), completion)
        self.assert_unpublished()

    def test_partial_store_cannot_be_promoted_by_a_pinned_receipt(self):
        case = self.case
        partial = self.root / "partial"
        doc = json.loads(case.raw)
        doc["evidence"].update(status="partial", rejectedBatches=1)
        partial.write_bytes(_compact(doc))
        partial.chmod(0o600)
        case.collection_pin = _digest(partial.read_bytes())
        case.store = self.root / "partial archive"
        producer = FlowStore(case.store)
        case.store_pin = producer.save(partial, case.collection_pin)
        case.receipt = self.root / "partial completion"
        grants = {(partial, case.store, case.receipt, case.collection_pin, case.store_pin)}
        result = producer.recover_collection(partial, case.receipt, case.collection_pin,
                                             case.store_pin, allowed_recoveries=grants)
        self.assertEqual(result, {"status": "incomplete", "coverage": "partial"})
        self.assertFalse(case.receipt.exists())
        # Even a syntactically correct, independently pinned claim cannot upgrade coverage.
        raw = _compact(dict(schema="jjamtong.collection-recovery.v1",
                            collectionSha256=case.collection_pin, storeSha256=case.store_pin))
        case.receipt.write_bytes(raw)
        case.receipt.chmod(0o600)
        case.receipt_pin = _digest(raw)
        self.assertEqual(case.call(), {"status": "incomplete"})
        self.assert_unpublished()

    def test_conflicts_aliases_and_concurrent_occupancy_preserve_existing_files(self):
        case = self.case
        with case.destination_grant() as grant:
            for target in (case.store, case.receipt, case.original,
                           case.original.with_name("INTERVAL.JSON")):
                self.assertEqual(case.call(target=target, destination_grant=grant),
                                 {"status": "path-conflict"})
        case.target.symlink_to(case.store)
        self.assertEqual(case.call(), {"status": "destination-conflict"})
        self.assertTrue(case.target.is_symlink())
        case.target.unlink()
        os.link(case.store, case.target)
        self.assertNotEqual(case.call()["status"], "restored")
        self.assertTrue(case.target.samefile(case.store))
        case.target.unlink()
        alias = self.root / "redirected-output"
        alias.symlink_to(case.target.parent, target_is_directory=True)
        self.assertNotEqual(case.call(target=alias / case.target.name)["status"], "restored")
        publish = collection_restore._publish

        def occupied(*args):
            case.target.write_bytes(b"another writer's data")
            case.target.chmod(0o600)
            publish(*args)

        with patch.object(collection_restore, "_publish", occupied):
            self.assertEqual(case.call(), {"status": "destination-conflict"})
        self.assertEqual(case.target.read_bytes(), b"another writer's data")
        self.assertEqual(list(case.target.parent.iterdir()), [case.target])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def data_volume_alias(self, directory):
        alias = Path("/System/Volumes/Data") / directory.relative_to("/")
        if (not alias.is_dir() or alias.resolve() != alias or not alias.samefile(directory)):
            self.skipTest("temporary directory has no symlink-free data-volume alias")
        return alias

    def check_original_alias(self, case, alias, *, statuses=("path-conflict",),
                             require_native_alias=False):
        case.original.write_bytes(case.raw)
        case.original.chmod(0o600)
        if require_native_alias and (not alias.exists() or not alias.samefile(case.original)):
            self.skipTest("filesystem does not alias these spellings")
        before = case.original.stat()
        for original_present in (True, False):
            if not original_present:
                case.original.unlink()
            for read in (True, False):
                with self.subTest(alias=alias, original_present=original_present, read=read):
                    with patch.object(collection_restore, "_file_bytes",
                                      wraps=collection_restore._file_bytes) as opened:
                        result = case.call(target=alias, read=read)
                    opened_paths = [call.args[0] for call in opened.call_args_list]
                    self.assertNotIn(case.original, opened_paths)
                    self.assertNotIn(alias, opened_paths)
                    self.assertIn(result, [dict(status=status) for status in statuses])
                    if original_present:
                        after = case.original.stat()
                        self.assertEqual((after.st_ino, after.st_mtime_ns),
                                         (before.st_ino, before.st_mtime_ns))
                        self.assertEqual(case.original.read_bytes(), case.raw)
                    else:
                        self.assertFalse(case.original.exists())
                        self.assertFalse(alias.exists())
                    self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_same_basename_in_another_directory_is_rejected_without_original_parent(self):
        case = self.case
        target = case.target.with_name(case.original.name)
        self.assertNotEqual(target.parent, case.original.parent)
        self.assertFalse(case.original.parent.exists())
        with patch.object(collection_restore, "_file_bytes",
                          wraps=collection_restore._file_bytes) as opened:
            self.assertEqual(case.call(target=target), {"status": "path-conflict"})
            self.assertEqual(case.call(target=target, read=True), {"status": "path-conflict"})
            opened.assert_not_called()
        self.assert_unpublished()
        self.assertFalse(case.original.parent.exists())
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_equivalent_basename_is_rejected_across_directories(self):
        case = self.case
        case.original.parent.mkdir(mode=0o700)
        self.check_original_alias(case, case.target.with_name(case.original.name.upper()))

    def test_canonically_equivalent_name_cannot_read_or_recreate_original(self):
        root = self.root / "unicode-case"
        case = RecoveryWorkspace(root, original_name="\u1f84.json")
        case.original.parent.mkdir(mode=0o700)
        alias = case.original.with_name("\u03b1\u0345\u0313\u0301.json")
        self.check_original_alias(case, alias)
        self.check_original_alias(case, case.target.with_name(alias.name))

    def test_native_unicode_alias_cannot_read_or_recreate_original(self):
        case = RecoveryWorkspace(self.root / "unicode-alias", nested=True,
                                 original_name="x\U00010570.json")
        case.original.parent.mkdir(mode=0o700)
        alias = case.original.with_name("x\U00010597.json")
        self.check_original_alias(case, alias, statuses=("path-conflict", "unsupported"),
                                  require_native_alias=True)

    def test_uncertain_spelling_is_unsupported_regardless_of_directory(self):
        for original, target in (("capture.json", "caf\u00e9.json"),
                                 ("caf\u00e9.json", "capture.json"),
                                 ("capture.json", "capture.json.")):
            with self.subTest(original=original, target=target), TemporaryDirectory(dir=self.root) as folder:
                case = RecoveryWorkspace(Path(folder).resolve(), original_name=original)
                case.original.parent.mkdir(mode=0o700)
                self.check_original_alias(case, case.original.with_name(target),
                                          statuses=("unsupported",))
                self.check_original_alias(case, case.target.with_name(target),
                                          statuses=("unsupported",))
                self.assertEqual(list(case.original.parent.iterdir()), [])
                self.assertEqual(list(case.target.parent.iterdir()), [])

    @unittest.skipUnless(sys.platform == "darwin", "requires a macOS data-volume alias")
    def test_data_volume_alias_cannot_read_or_recreate_original(self):
        case = self.case
        case.original.parent.mkdir(mode=0o700)
        alias = self.data_volume_alias(case.original.parent) / case.original.name
        self.check_original_alias(case, alias)

        # Another basename in that directory is a distinct destination.
        sibling = alias.with_name("recovered.json")
        self.assertEqual(case.call(target=sibling), dict(status="restored", **case.pins))
        self.assertEqual(sibling.read_bytes(), case.raw)

    @unittest.skipUnless(sys.platform == "darwin", "requires a macOS data-volume alias")
    def test_canonically_equivalent_name_under_data_volume_alias_is_excluded(self):
        root = self.root / "aliased-unicode-case"
        case = RecoveryWorkspace(root, nested=True, original_name="\u1f84.json")
        case.original.parent.mkdir(mode=0o700)
        alias = self.data_volume_alias(case.original.parent) / "\u03b1\u0345\u0313\u0301.json"
        self.check_original_alias(case, alias)

    @unittest.skipUnless(sys.platform == "darwin", "requires a macOS data-volume alias")
    def test_uncertain_spelling_under_data_volume_alias_is_excluded(self):
        case = self.case
        case.original.parent.mkdir(mode=0o700)
        alias = self.data_volume_alias(case.original.parent) / "caf\u00e9.json"
        self.check_original_alias(case, alias, statuses=("unsupported",))

    def test_writes_through_an_existing_archive_handle_do_not_change_the_snapshot(self):
        case = self.case
        publish = collection_restore._publish
        with case.store.open("r+b", buffering=0) as writer:
            def change_archive(*args):
                # This handle predates authorization and chmod could not revoke it.
                writer.write(b"x" * len(case.store_raw))
                publish(*args)

            with patch.object(collection_restore, "_publish", change_archive):
                self.assertEqual(case.call(), dict(status="restored", **case.pins))
        self.assertEqual(case.target.read_bytes(), case.raw)
        self.assertEqual(case.store.read_bytes(), b"x" * len(case.store_raw))
        self.assertEqual(case.call(), {"status": "store-mismatch"})
        self.assertEqual(case.target.read_bytes(), case.raw)

    def test_revocation_after_staging_denies_the_commit(self):
        case = self.case
        access = case.access()
        authorize = access._authorize

        @contextmanager
        def revoke_after_stage(reads, write):
            with authorize(reads, write):
                yield
            if list(self.scratch.iterdir()):
                access.revoke()

        with patch.object(access, "_authorize", revoke_after_stage):
            with patch.object(collection_restore, "_publish", side_effect=AssertionError):
                self.assertEqual(case.call(access=access), {"status": "restricted"})
        self.assert_unpublished()
        self.assertEqual(case.call(), dict(status="restored", **case.pins))
        self.assertEqual(case.call(access=access, read=True), {"status": "restricted"})

    def test_nonprivate_mode_after_staging_denies_publication(self):
        for mode in (0o300, 0o755):
            with self.subTest(mode=oct(mode)):
                self.check_permission_revocation(self.case.target.parent, mode)

    def test_another_private_directory_cannot_take_over_a_staged_publication(self):
        case = self.case
        parent = case.target.parent
        moved = parent.with_name("previous output")
        neighbor = "keep.json"
        (parent / neighbor).write_bytes(b"unrelated result")
        publish = collection_restore._publish

        def replace_parent(*args):
            parent.rename(moved)
            parent.mkdir(mode=0o700)
            publish(*args)

        with patch.object(collection_restore, "_publish", replace_parent):
            self.assertEqual(case.call(), {"status": "restricted"})
        self.assert_unpublished()
        self.assertEqual(list(moved.iterdir()), [moved / neighbor])
        self.assertEqual((moved / neighbor).read_bytes(), b"unrelated result")
        self.assertEqual(case.call(), dict(status="restored", **case.pins))
        self.assertEqual(case.target.read_bytes(), case.raw)

    @contextmanager
    def before_native_rename(self, action, *, after_commit=None):
        libc = ctypes.CDLL(None, use_errno=True)
        symbol = "renameatx_np" if sys.platform == "darwin" else "renameat2"
        native_rename = getattr(libc, symbol)
        native_rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                                  ctypes.c_char_p, ctypes.c_uint)
        native_rename.restype = ctypes.c_int

        def rename(*args):
            action()
            result = native_rename(*args)
            if result == 0 and after_commit is not None:
                after_commit()
            return result

        # Schedule the change after preflight and still execute the real syscall.
        boundary = SimpleNamespace(**{symbol: rename})
        with patch.object(ctypes, "CDLL", return_value=boundary):
            yield

    def test_replacement_at_native_rename_cannot_receive_the_collection(self):
        case = self.case
        parent = case.target.parent
        moved = self.root / "detached output"
        neighbor = parent / "keep.json"
        neighbor.write_bytes(b"unrelated result")

        def replace_parent():
            parent.rename(moved)
            parent.mkdir(mode=0o700)

        with self.before_native_rename(replace_parent):
            self.assertEqual(case.call(), {"status": "retry-required"})
        self.assert_unpublished()
        self.assertEqual(case.call(read=True), {"status": "destination-missing"})
        committed = moved / case.target.name
        before = committed.stat()
        self.assertEqual(committed.read_bytes(), case.raw)
        self.assertEqual((moved / neighbor.name).read_bytes(), b"unrelated result")

        parent.rmdir()
        moved.rename(parent)
        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(read=True), expected)
        self.assertEqual(case.call(), expected)
        after = case.target.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_changed_ancestry_requires_retry_even_when_the_parent_object_matches(self):
        case = self.case
        parent = case.target.parent
        ancestor = parent.parent
        moved = self.root / "former ancestor"

        def replace_ancestor():
            ancestor.rename(moved)
            ancestor.mkdir(mode=0o700)
            (moved / parent.name).rename(parent)

        with case.destination_grant() as grant:
            with self.before_native_rename(replace_ancestor):
                self.assertEqual(case.call(destination_grant=grant), {"status": "retry-required"})
            before = case.target.stat()
            expected = dict(status="restored", **case.pins)
            self.assertEqual(case.call(read=True, destination_grant=grant), expected)
            self.assertEqual(case.call(destination_grant=grant), expected)
        after = case.target.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(case.target.read_bytes(), case.raw)
        self.assertEqual(list(moved.iterdir()), [])
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_redirection_at_native_rename_cannot_recreate_the_original(self):
        case = self.case
        case.original.parent.mkdir(mode=0o700)
        parent = case.target.parent
        moved = self.root / "approved output"

        def redirect_parent():
            parent.rename(moved)
            parent.symlink_to(case.original.parent, target_is_directory=True)

        with self.before_native_rename(redirect_parent):
            self.assertEqual(case.call(), {"status": "retry-required"})
        self.assertTrue(parent.is_symlink())
        self.assertEqual(list(case.original.parent.iterdir()), [])
        self.assertEqual((moved / case.target.name).read_bytes(), case.raw)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_moving_open_parent_to_original_parent_in_native_rename_window(self):
        case = self.case
        parent = case.target.parent
        original_parent = case.original.parent
        self.assertFalse(original_parent.exists())

        with self.before_native_rename(lambda: parent.rename(original_parent)):
            self.assertEqual(case.call(), {"status": "retry-required"})

        committed = original_parent / case.target.name
        before = committed.stat()
        self.assertEqual(committed.read_bytes(), case.raw)
        self.assertEqual(list(original_parent.iterdir()), [committed])
        self.assertFalse(case.original.exists())
        self.assertFalse(parent.exists())
        self.assertEqual(list(self.scratch.iterdir()), [])

        original_parent.rename(parent)
        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(read=True), expected)
        self.assertEqual(case.call(), expected)
        after = case.target.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertFalse(original_parent.exists())
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_mode_change_in_native_rename_window_requires_replay(self):
        case = self.case
        parent = case.target.parent
        for mode in (0o300, 0o755):
            with self.subTest(mode=oct(mode)):
                try:
                    with self.before_native_rename(lambda: parent.chmod(mode)):
                        self.assertEqual(case.call(), {"status": "retry-required"})
                    self.assertEqual(case.call(read=True), {"status": "restricted"})
                finally:
                    parent.chmod(0o700)
                before = case.target.stat()
                self.assertEqual(case.target.read_bytes(), case.raw)
                expected = dict(status="restored", **case.pins)
                self.assertEqual(case.call(read=True), expected)
                self.assertEqual(case.call(), expected)
                after = case.target.stat()
                self.assertEqual((after.st_ino, after.st_mtime_ns),
                                 (before.st_ino, before.st_mtime_ns))
                self.assertEqual(list(parent.iterdir()), [case.target])
                case.target.unlink()
                self.assert_unpublished()
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_kernel_denies_rename_when_directory_write_permission_is_revoked(self):
        self.check_permission_revocation(self.case.target.parent, 0o500, at_rename=True)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_open_denies_rename_when_ancestor_search_permission_is_revoked(self):
        self.check_permission_revocation(self.case.target.parent.parent, 0o600)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_ancestor_search_revocation_after_open_requires_replay(self):
        case = self.case
        ancestor = case.target.parent.parent
        before = ancestor.stat().st_mode & 0o777
        with case.destination_grant() as grant:
            try:
                with self.before_native_rename(lambda: ancestor.chmod(0o600)):
                    self.assertEqual(case.call(destination_grant=grant), {"status": "retry-required"})
                self.assertEqual(case.call(read=True, destination_grant=grant), {"status": "restricted"})
                self.assertEqual(case.call(destination_grant=grant), {"status": "restricted"})
            finally:
                ancestor.chmod(before)
            committed = case.target.stat()
            self.assertEqual(case.target.read_bytes(), case.raw)
            expected = dict(status="restored", **case.pins)
            self.assertEqual(case.call(read=True, destination_grant=grant), expected)
            self.assertEqual(case.call(destination_grant=grant), expected)
        current = case.target.stat()
        self.assertEqual((current.st_ino, current.st_mtime_ns),
                         (committed.st_ino, committed.st_mtime_ns))
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertFalse(case.original.exists())

    def test_missing_exclusive_rename_is_unsupported(self):
        case = self.case
        with patch.object(ctypes, "CDLL", return_value=SimpleNamespace()):
            self.assertEqual(case.call(), {"status": "unsupported"})
        self.assert_unpublished()
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def check_permission_revocation(self, directory, mode, *, at_rename=False):
        case = self.case
        publish = collection_restore._publish

        def revoke_os_access():
            directory.chmod(mode)
            if mode == 0o600:
                with self.assertRaises(PermissionError):
                    case.target.stat()

        def revoke_before_publish(*args):
            revoke_os_access()
            publish(*args)

        before = directory.stat().st_mode & 0o777
        intercept = (self.before_native_rename(revoke_os_access) if at_rename else
                     patch.object(collection_restore, "_publish", revoke_before_publish))
        try:
            with intercept:
                result = case.call()
            if mode == 0o600:
                self.assertEqual(case.call(read=True), {"status": "restricted"})
            self.assertEqual(result, {"status": "restricted"})
            self.assertEqual(list(self.scratch.iterdir()), [])
        finally:
            directory.chmod(before)
        self.assert_unpublished()
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_short_write_and_uncertain_rename_result(self):
        case = self.case
        write = os.write
        with patch.object(collection_restore.os, "write", lambda fd, raw: write(fd, raw[:5])):
            self.assertEqual(case.call(), {"status": "retry-required"})
        self.assert_unpublished()
        publish = collection_restore._publish

        def lost(*args):
            publish(*args)
            raise OSError(errno.EIO, "Response lost after rename")

        with patch.object(collection_restore, "_publish", lost):
            self.assertEqual(case.call(), {"status": "retry-required"})
        inode = case.target.stat().st_ino
        self.assertEqual(case.call(), dict(status="restored", **case.pins))
        self.assertEqual(case.target.stat().st_ino, inode)
        self.assertEqual(list(case.target.parent.iterdir()), [case.target])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_postcommit_readback_detects_changed_bytes_and_leaves_the_file(self):
        case = self.case
        unrelated = b"different writer's collection"
        with self.before_native_rename(lambda: None,
                                       after_commit=lambda: case.target.write_bytes(unrelated)):
            self.assertEqual(case.call(), {"status": "retry-required"})
        before = case.target.stat()
        self.assertEqual(case.call(read=True), {"status": "destination-conflict"})
        self.assertEqual(case.call(), {"status": "destination-conflict"})
        after = case.target.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(case.target.read_bytes(), unrelated)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    @contextmanager
    def during_destination_read(self, change):
        target = self.case.target
        read = os.read

        def read_then_change(fd, size):
            data = read(fd, size)
            if data and target.exists() and os.path.samestat(os.fstat(fd), target.stat()):
                change()
            return data

        with patch.object(os, "read", read_then_change):
            yield

    def test_existing_readback_rejects_parent_moved_before_read(self):
        case = self.case
        parent = case.target.parent
        moved = self.root / "relocated directory"
        expected = dict(status="restored", **case.pins)
        existing = collection_restore._existing
        detached = moved / case.target.name

        def move_before_read(*args):
            parent.rename(moved)
            parent.mkdir(mode=0o700)
            detached.write_bytes(case.raw)
            detached.chmod(0o600)
            return existing(*args)

        for read in (True, False):
            with self.subTest(read=read):
                self.assert_unpublished()
                with patch.object(collection_restore, "_existing", move_before_read):
                    result = case.call(read=read)
                self.assert_unpublished()
                self.assertEqual(case.call(read=True), {"status": "destination-missing"})
                self.assertEqual(detached.read_bytes(), case.raw)
                before = detached.stat()
                parent.rmdir()
                moved.rename(parent)
                try:
                    self.assertEqual(result, {"status": "retry-required"})
                    self.assertEqual(case.call(read=read), expected)
                    self.assertTrue(os.path.samestat(case.target.stat(), before))
                finally:
                    case.target.unlink()

    def test_existing_readback_rejects_replaced_ancestor_during_read(self):
        case = self.case
        parent = case.target.parent
        ancestor = parent.parent
        moved = self.root / "relocated ancestor"
        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(), expected)
        before = case.target.stat()

        def replace_ancestor():
            ancestor.rename(moved)
            ancestor.mkdir(mode=0o700)
            (moved / parent.name).rename(parent)

        with case.destination_grant() as grant:
            with self.during_destination_read(replace_ancestor):
                result = case.call(read=True, destination_grant=grant)
            self.assertTrue(moved.is_dir())
            self.assertEqual(result, {"status": "retry-required"})
            self.assertEqual(case.call(read=True, destination_grant=grant), expected)
        after = case.target.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(case.target.read_bytes(), case.raw)

    def test_final_parent_open_followed_by_ancestor_symlink_requires_retry(self):
        case = self.case
        expected = dict(status="restored", **case.pins)
        for operation, final_open in (("lookup", 2), ("replay", 2), ("publish", 4),
                                      ("concurrent", 4)):
            with self.subTest(operation=operation):
                target = case.target.parent / operation / "branch" / case.target.name
                parent = target.parent
                parent.mkdir(mode=0o700, parents=True)
                ancestor = target.parents[2 if operation in ("lookup", "publish") else 1]
                moved = self.root / "detached ancestry"
                detached = moved / target.relative_to(ancestor)
                read = operation == "lookup"

                def occupy():
                    target.write_bytes(case.raw)
                    target.chmod(0o600)

                if operation in ("lookup", "replay"):
                    self.assertEqual(case.call(target=target), expected)

                real_open = os.open
                opens = 0

                def open_then_move(path, flags, mode=0o777, *, dir_fd=None):
                    nonlocal opens
                    fd = real_open(path, flags, mode, dir_fd=dir_fd)
                    if path == parent.name and flags & os.O_DIRECTORY:
                        opens += 1
                        if opens == final_open:
                            ancestor.rename(moved)
                            ancestor.symlink_to(moved, target_is_directory=True)
                    return fd

                try:
                    at_rename = occupy if operation == "concurrent" else lambda: None
                    with self.before_native_rename(at_rename):
                        with patch.object(os, "open", open_then_move):
                            result = case.call(target=target, read=read)
                    self.assertEqual(opens, final_open)
                    self.assertTrue(ancestor.is_symlink())
                    self.assertEqual(detached.read_bytes(), case.raw)
                    before = detached.stat()
                    self.assertTrue(os.path.samestat(target.stat(), before))
                    self.assertEqual(case.call(target=target, read=True), {"status": "retry-required"})
                    self.assertEqual(result, {"status": "retry-required"})
                finally:
                    if ancestor.is_symlink():
                        ancestor.unlink()
                        moved.rename(ancestor)
                self.assertEqual(case.call(target=target, read=read), expected)
                after = target.stat()
                self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)
        self.assertFalse(case.original.exists())

    def test_final_leaf_stat_followed_by_real_ancestor_replacement_requires_retry(self):
        case = self.case
        parent = case.target.parent
        ancestor = parent.parent
        moved = self.root / "first ancestry"
        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(), expected)
        before = case.target.stat()
        parent_before = parent.stat()
        ancestor_before = ancestor.stat()
        lstat = Path.lstat

        def stat_then_replace(path):
            info = lstat(path)
            if path == case.target and not moved.exists():
                ancestor.rename(moved)
                ancestor.mkdir(mode=0o700)
                (moved / parent.name).rename(parent)
            return info

        with patch.object(Path, "lstat", stat_then_replace):
            result = case.call(read=True)
        self.assertTrue(os.path.samestat(moved.stat(), ancestor_before))
        self.assertTrue(os.path.samestat(parent.stat(), parent_before))
        self.assertTrue(os.path.samestat(case.target.stat(), before))
        self.assertEqual(result, {"status": "retry-required"})
        self.assertEqual(case.call(read=True), expected)

    def test_final_leaf_stat_followed_by_parent_mode_change_requires_retry(self):
        case = self.case
        parent = case.target.parent
        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(), expected)
        before = case.target.stat()
        lstat = Path.lstat

        def stat_then_chmod(path):
            info = lstat(path)
            if path == case.target:
                parent.chmod(0o755)
            return info

        try:
            with patch.object(Path, "lstat", stat_then_chmod):
                self.assertEqual(case.call(read=True), {"status": "retry-required"})
            self.assertEqual(case.call(read=True), {"status": "restricted"})
        finally:
            parent.chmod(0o700)
        self.assertEqual(case.call(read=True), expected)
        self.assertTrue(os.path.samestat(case.target.stat(), before))

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_final_scan_observing_ancestor_search_revocation_requires_retry(self):
        case = self.case
        expected = dict(status="restored", **case.pins)
        lstat = Path.lstat
        for operation, depth, after_sample in (("publication", 1, False), ("lookup", 2, False),
                                               ("replay", 3, False), ("lookup", 1, True)):
            with self.subTest(operation=operation, depth=depth, after_sample=after_sample):
                parent = self.root / f"{operation}-{depth}"
                for level in range(depth):
                    parent /= f"level-{level}"
                parent.mkdir(mode=0o700, parents=True)
                target = parent / "recovered"
                ancestor = target.parents[depth]
                mode = stat.S_IMODE(ancestor.stat().st_mode)
                before = None
                checked_parent = False

                def stat_during_revocation(path):
                    nonlocal before, checked_parent
                    revoke = path == ancestor and checked_parent
                    if revoke and not after_sample:
                        ancestor.chmod(0o600)
                    info = lstat(path)
                    if revoke and after_sample:
                        ancestor.chmod(0o600)
                    if path == target:
                        before = info
                    if path == target.parent and before is not None:
                        checked_parent = True
                    return info

                if operation != "publication":
                    self.assertEqual(case.call(target=target), expected)
                try:
                    with patch.object(Path, "lstat", stat_during_revocation):
                        result = case.call(target=target, read=operation == "lookup")
                    self.assertTrue(checked_parent)
                    self.assertEqual(stat.S_IMODE(ancestor.stat().st_mode), 0o600)
                    with self.assertRaises(PermissionError) as denied:
                        target.read_bytes()
                    self.assertEqual(denied.exception.errno, errno.EACCES)
                    self.assertEqual(case.call(target=target, read=True), {"status": "restricted"})
                finally:
                    ancestor.chmod(mode)
                self.assertEqual(result, {"status": "retry-required"})
                self.assertEqual(case.call(target=target, read=True), expected)
                self.assertEqual(case.call(target=target), expected)
                self.assertTrue(os.path.samestat(target.stat(), before))
                self.assertEqual(target.read_bytes(), case.raw)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)
        self.assertFalse(case.original.exists())

    def test_final_scan_rechecks_root_identity_and_permission_metadata(self):
        case = self.case
        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(), expected)
        before = case.target.stat()
        root = Path(case.target.anchor)
        lstat = Path.lstat

        # Inject only the root's reported metadata. The running filesystem's
        # root directory is outside the temporary workspace.
        for field in (stat.ST_INO, stat.ST_MODE, stat.ST_UID, stat.ST_GID):
            with self.subTest(field=field):
                observed = False

                def stat_with_root_change(path):
                    nonlocal observed
                    info = lstat(path)
                    if path != root:
                        return info
                    observed = True
                    fields = list(info)
                    fields[field] ^= 0o020
                    return os.stat_result(fields)

                with patch.object(Path, "lstat", stat_with_root_change):
                    self.assertEqual(case.call(read=True), {"status": "retry-required"})
                self.assertTrue(observed)
        self.assertEqual(case.call(read=True), expected)
        self.assertTrue(os.path.samestat(case.target.stat(), before))

    def test_publication_readback_rejects_parent_moved_during_read(self):
        case = self.case
        parent = case.target.parent
        moved = self.root / "relocated directory"
        expected = dict(status="restored", **case.pins)

        def move_parent():
            parent.rename(moved)
            parent.mkdir(mode=0o700)

        for already_occupied in (False, True):
            with self.subTest(already_occupied=already_occupied):
                def occupy():
                    if already_occupied:
                        case.target.write_bytes(case.raw)
                        case.target.chmod(0o600)

                with self.before_native_rename(occupy), self.during_destination_read(move_parent):
                    result = case.call()
                self.assert_unpublished()
                self.assertEqual(case.call(read=True), {"status": "destination-missing"})
                committed = moved / case.target.name
                before = committed.stat()
                self.assertEqual(committed.read_bytes(), case.raw)
                parent.rmdir()
                moved.rename(parent)
                self.assertEqual(result, {"status": "retry-required"})
                self.assertEqual(case.call(), expected)
                after = case.target.stat()
                self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                case.target.unlink()
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_existing_readback_rejects_replaced_leaf_during_read(self):
        case = self.case
        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(), expected)
        moved = case.target.with_name("former.json")
        before = case.target.stat()

        def replace_leaf():
            case.target.rename(moved)
            case.target.write_bytes(case.raw)
            case.target.chmod(0o600)

        with self.during_destination_read(replace_leaf):
            result = case.call(read=True)
        self.assertTrue(os.path.samestat(moved.stat(), before))
        self.assertFalse(os.path.samestat(case.target.stat(), before))
        self.assertEqual(result, {"status": "retry-required"})
        self.assertEqual(case.call(read=True), expected)
        self.assertEqual(moved.read_bytes(), case.raw)

    def test_existing_readback_rejects_same_size_write_during_read(self):
        case = self.case
        self.assertEqual(case.call(), dict(status="restored", **case.pins))
        before = case.target.stat()
        replacement = b"x" * before.st_size

        def overwrite():
            case.target.write_bytes(replacement)
            os.utime(case.target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))

        with self.during_destination_read(overwrite):
            self.assertEqual(case.call(read=True), {"status": "retry-required"})
        self.assertEqual(case.call(), {"status": "destination-conflict"})
        self.assertTrue(os.path.samestat(case.target.stat(), before))
        self.assertEqual(case.target.read_bytes(), replacement)

    def test_staging_inside_the_destination_parent_is_unsupported(self):
        case = self.case
        with patch.object(tempfile, "tempdir", str(case.target.parent)):
            self.assertEqual(case.call(), {"status": "unsupported"})
        self.assert_unpublished()
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    @unittest.skipUnless(sys.platform == "darwin", "requires a macOS data-volume alias")
    def test_staging_under_aliased_destination_parent_is_unsupported(self):
        case = self.case
        destination_parent = case.target.parent
        nested = destination_parent / "temporary" / "pending"
        nested.mkdir(mode=0o700, parents=True)
        alias = self.data_volume_alias(destination_parent)
        for scratch, name in ((alias, "direct.json"),
                              (alias / nested.relative_to(destination_parent), "nested.json")):
            with self.subTest(scratch=scratch):
                with patch.object(tempfile, "tempdir", str(scratch)):
                    with patch.object(os, "mkdir", wraps=os.mkdir) as mkdir:
                        result = case.call(target=destination_parent / name)
                    mkdir.assert_not_called()
                    self.assertEqual(result, {"status": "unsupported"})
                self.assertEqual(set(destination_parent.iterdir()), {nested.parent})
                self.assertEqual(list(nested.iterdir()), [])

        expected = dict(status="restored", **case.pins)
        self.assertEqual(case.call(), expected)
        before = case.target.stat()
        with patch.object(tempfile, "tempdir", str(alias)):
            self.assertEqual(case.call(read=True), expected)
            self.assertEqual(case.call(), expected)
        after = case.target.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(set(destination_parent.iterdir()), {nested.parent, case.target})
        self.assertEqual(case.target.read_bytes(), case.raw)
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_concurrent_identical_publications_converge(self):
        case = self.case
        staged = collection_restore._staged
        ready = Barrier(2, timeout=10)

        @contextmanager
        def both_staged(destination_parent_info, raw):
            with staged(destination_parent_info, raw) as pending:
                ready.wait()
                yield pending

        with patch.object(collection_restore, "_staged", both_staged):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: case.call(), range(2)))
        self.assertEqual(results, [dict(status="restored", **case.pins)] * 2)
        self.assertEqual(list(case.target.parent.iterdir()), [case.target])
        self.assertEqual(case.target.read_bytes(), case.raw)

    def test_real_file_descriptor_exhaustion_in_terminal_consumer(self):
        case = self.case
        script = """
import errno
import os
from pathlib import Path
import resource
import sys
import tempfile
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from jjamtong.tools.evidence_web.collection_restore import (
    CollectionRestoreAccess, CollectionRestoreDestinationGrant,
)
from jjamtong.tools.evidence_web.flow_store import FlowStore
store, receipt, original, target = map(Path, sys.argv[2:6])
collection, stored, completed = sys.argv[6:]
access = CollectionRestoreAccess(reads={(store, stored), (receipt, completed)},
                                 writes={(original, target, collection)})
directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
try:
    grant = CollectionRestoreDestinationGrant(directory, target.name)
finally:
    os.close(directory)
def restore():
    return FlowStore(store).restore_collection(receipt, target, collection, stored, completed,
                                               original=original, access=access,
                                               destination_grant=grant)
scratch = Path(tempfile.gettempdir())
soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
real_open = os.open
fds = []
def fill():
    try:
        while True:
            fds.append(real_open(os.devnull, os.O_RDONLY))
    except OSError as exc:
        if exc.errno != errno.EMFILE:
            raise
def release():
    while fds:
        os.close(fds.pop())
def exhaust_on_create(path, flags, mode=0o777, *, dir_fd=None):
    if flags & os.O_CREAT:
        fill()
    return real_open(path, flags, mode, dir_fd=dir_fd)
resource.setrlimit(resource.RLIMIT_NOFILE, (40, hard))
try:
    fill()
    result = restore()
    if result != {'status': 'receipt-unavailable'}:
        raise RuntimeError(result)
    release()
    with patch.object(os, 'open', exhaust_on_create):
        result = restore()
    if result != {'status': 'retry-required'}:
        raise RuntimeError(result)
finally:
    release()
    resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
if list(target.parent.iterdir()) or list(scratch.iterdir()):
    raise RuntimeError('Unexpected publication under file descriptor exhaustion')
result = restore()
grant.close()
if result['status'] != 'restored':
    raise RuntimeError(result)
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", script,
                        str(Path(__file__).resolve().parents[1]), str(case.store), str(case.receipt),
                        str(case.original), str(case.target), case.collection_pin, case.store_pin,
                        case.receipt_pin], cwd=self.root,
                       env=dict(os.environ, TMPDIR=str(self.scratch)), check=True, timeout=15)
        self.assertEqual(case.target.read_bytes(), case.raw)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(case.store.read_bytes(), case.store_raw)
        self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)
