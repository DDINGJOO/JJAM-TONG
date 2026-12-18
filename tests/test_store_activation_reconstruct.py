from hashlib import sha256
import os
import unittest
from unittest.mock import patch

import test_store_collection_activation as fixtures
from jjamtong.tools.evidence_web.flow_store import FlowStore


class ReconstructSelectionTest(unittest.TestCase):
    def setUp(self):
        case = fixtures.CollectionActivationTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.fixture = case
        self.source = case.root / "input"
        self.target = case.root / "recovered"
        self.pin = case.activate()
        self.marker = case.marker.read_bytes()
        self.expected = case.candidate[0].read_bytes()
        case.candidate[0].unlink()

    def restore(self, expected, **options):
        case = self.fixture
        args = dict(activation_sha256=self.pin, original=case.original, candidate=case.candidate,
                    collection=self.source, destination=self.target, allowed_stores=case.grants)
        result = FlowStore(case.marker).reconstruct_collection_activation(**dict(args, **options))
        if expected == "active":
            self.assertEqual(dict(status="active", storeSha256=case.candidate[1],
                                  collectionSha256=case.candidate[2]), result)
        else:
            self.assertEqual(dict(status=expected), result)
        self.assertEqual(self.marker, case.marker.read_bytes())
        self.assertEqual(case.original[1], sha256(case.original[0].read_bytes()).hexdigest())
        self.assertFalse(case.candidate[0].exists())

    def test_restart_after_write_failure_and_lost_reply(self):
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", side_effect=OSError("private")):
            self.restore("retry-required")
        self.assertFalse(self.target.exists())
        publish = FlowStore._publish

        def lose_reply(store, raw):
            self.assertTrue(publish(store, raw))
            raise OSError("private")

        with patch.object(FlowStore, "_publish", lose_reply):
            self.restore("retry-required")
        inode = self.target.stat().st_ino
        self.restore("active")
        self.assertEqual(inode, self.target.stat().st_ino)
        self.assertEqual(self.expected, self.target.read_bytes())
        case = self.fixture
        reopened = FlowStore(case.marker).resume_collection_activation(
            self.pin, case.original, (self.target, *case.candidate[1:]), allowed_stores=case.grants)
        self.assertEqual("active", reopened["status"])

    def test_record_grants_and_separate_pins(self):
        case = self.fixture
        self.restore("invalid-record", activation_sha256="0" * 64)
        for entry in (case.original, case.candidate):
            self.restore("restricted", allowed_stores={entry[1]})
        path, store, source = case.candidate
        self.restore("invalid-record", candidate=(path, "0" * 64, source))
        self.restore("invalid-record", candidate=(path, store, "0" * 64))
        self.assertFalse(self.target.exists())

    def test_no_fallback_or_unverified_publication(self):
        case = self.fixture
        self.restore("invalid-store", collection=case.root / "missing")
        for name, changes in (("other", dict(buildSha256="5" * 64)),
                              ("partial", dict(status="partial", rejectedBatches=1)),
                              ("wrong-store", {})):
            path, store, source = case.snapshot(name, "c", extra=True, **changes)
            self.restore("invalid-store")
            # Even a pinned selection must satisfy the original activation rules.
            if not changes:
                store = case.candidate[1]
            entry = (path, store, source)
            raw = FlowStore._activation_bytes(case.original, entry, store)
            case.marker.write_bytes(raw)
            result = FlowStore(case.marker).reconstruct_collection_activation(
                sha256(raw).hexdigest(), case.original, entry, self.source, self.target,
                allowed_stores={case.original[1], store})
            self.assertEqual({"other": "different-build", "partial": "incomplete",
                              "wrong-store": "invalid-store"}[name], result["status"])
            case.marker.write_bytes(self.marker)
            self.assertFalse(self.target.exists())

    def test_conflicts_preserve_files(self):
        case = self.fixture
        for path in (case.marker, case.original[0], case.candidate[0], self.source):
            self.restore("conflict", destination=path)
        self.target.write_bytes(b"existing")
        self.restore("conflict")
        self.assertEqual(b"existing", self.target.read_bytes())
        self.target.unlink()
        self.target.symlink_to(case.candidate[0].absolute())
        self.restore("conflict")
        self.target.unlink()
        os.link(case.original[0], self.target)
        self.restore("conflict")

    def test_explicit_original_selection_needs_no_candidate(self):
        case = self.fixture
        marker = case.root / "rollback"
        pin = case.activate(marker=marker, selected=case.original[1])
        duplicate = case.snapshot("duplicate", "a")
        self.assertEqual(case.original[1:], duplicate[1:])
        case.original[0].unlink()
        restored = FlowStore(marker).reconstruct_collection_activation(
            pin, case.original, case.candidate, self.source, self.target,
            allowed_stores={case.original[1]})
        self.assertEqual("active", restored["status"])
        self.assertEqual(duplicate[0].read_bytes(), self.target.read_bytes())
        self.assertFalse(case.original[0].exists())


if __name__ == "__main__":
    unittest.main()
