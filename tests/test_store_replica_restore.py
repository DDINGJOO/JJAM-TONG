from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class ReplicaRestoreTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.primary = root / "original"
        self.replica = root / "other" / "copy"
        self.replica.parent.mkdir()
        self.evidence = dict(status="partial", buildSha256="a"*64, sourceSha256="b"*64,
                             logSha256="c"*64, matchedSpans=1, mismatchedSpans=1,
                             rejectedBatches=0, conflictingSpans=0,
                             traces=[dict(traceSha256="d"*64, spanCount=1,
                                          startUnixNano="7", endUnixNano="9")])
        source = root / "collection"
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                              evidence=self.evidence)).encode()
        source.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()
        self.digest = FlowStore(self.primary).save(source, self.pin)
        self.assertEqual(self.digest, FlowStore(self.replica).save(source, self.pin))

    def restore(self):
        return FlowStore(self.primary).load_with_replica(self.replica, self.digest, self.pin)

    def test_restart_missing_damage_and_return_to_primary(self):
        original = self.primary.read_bytes()
        before = self.replica.stat().st_mtime_ns
        self.primary.unlink()
        expected = dict(status="restored", source="replica", primaryFailure="missing",
                        evidence=self.evidence)
        self.assertEqual(expected, self.restore())
        self.assertFalse(self.primary.exists())
        self.primary.write_bytes(b"{")
        self.primary.chmod(0o600)
        self.assertEqual(dict(expected, primaryFailure="digest_mismatch"), self.restore())
        self.assertEqual(b"{", self.primary.read_bytes())
        self.assertEqual(original, self.replica.read_bytes())
        self.assertEqual(before, self.replica.stat().st_mtime_ns)
        self.primary.write_bytes(original)
        self.assertEqual(dict(expected, source="primary", primaryFailure=None), self.restore())

    def test_different_build_untrusted_version_and_both_missing(self):
        self.primary.unlink()
        original = self.replica.read_bytes()
        self.replica.write_bytes(original.replace(b"a"*64, b"e"*64))
        self.assertEqual(dict(status="unavailable", source=None, primaryFailure="missing",
                              replicaFailure="digest_mismatch"), self.restore())
        raw = original.replace(b"flow.v1", b"flow.v2")
        self.replica.write_bytes(raw)
        self.digest = sha256(raw).hexdigest()
        self.assertEqual("invalid_record", self.restore()["replicaFailure"])
        self.replica.unlink()
        self.assertEqual(dict(status="unavailable", source=None, primaryFailure="missing",
                              replicaFailure="missing"), self.restore())

    def test_collection_pin_and_permission_fail_closed(self):
        self.pin = "e"*64
        result = self.restore()
        self.assertEqual("invalid_record", result["primaryFailure"])
        self.assertEqual("not_attempted", result["replicaFailure"])
        with patch("jjamtong.tools.evidence_web.flow_store._read", side_effect=PermissionError) as read:
            self.assertEqual(dict(status="unavailable", source=None, primaryFailure="restricted",
                                  replicaFailure="not_attempted"), self.restore())
            self.assertEqual(1, read.call_count)
        self.primary.chmod(0o644)
        self.assertEqual("restricted", self.restore()["primaryFailure"])
        self.primary.unlink()
        self.primary.symlink_to(self.replica.absolute())
        self.assertEqual("not_attempted", self.restore()["replicaFailure"])
