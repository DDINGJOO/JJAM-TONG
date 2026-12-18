from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class ReplicaAuditTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.primary = root / "original"
        self.backup = root / "other" / "spare"
        self.backup.parent.mkdir()
        self.source = root / "input"
        self.pins = self.save(self.primary, "a")
        self.raw = self.primary.read_bytes()

    def save(self, path, build):
        evidence = dict(status="unresolved", sourceSha256="1"*64, logSha256="2"*64,
                        buildSha256=build*64, traces=[], matchedSpans=0, mismatchedSpans=0,
                        rejectedBatches=0, conflictingSpans=0)
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                              previous=None, evidence=evidence)).encode()
        self.source.write_bytes(raw)
        pin = sha256(raw).hexdigest()
        return FlowStore(path).save(self.source, pin), pin

    def audit(self):
        return FlowStore(self.primary).audit_replica(self.backup, *self.pins)

    def create(self):
        FlowStore(self.primary).create_replica(self.backup, *self.pins)

    def test_rehearsal_and_retry_after_read_failure(self):
        self.assertEqual(self.audit(), dict(status="degraded", primary="verified",
                                            replica="missing", action="prepare_replica"))
        self.create()
        with patch("jjamtong.tools.evidence_web.flow_store._read",
                   side_effect=[self.raw, OSError("private path")]):
            self.assertEqual(self.audit(), dict(status="degraded", primary="verified",
                                                replica="read_error", action="prepare_replica"))
        self.assertEqual(self.primary.read_bytes(), self.raw)
        self.assertEqual(self.backup.read_bytes(), self.raw)
        self.assertEqual(self.audit(), dict(status="ready", primary="verified",
                                            replica="verified", action="none"))
        self.primary.write_bytes(b"broken")
        self.assertEqual(self.audit(), dict(status="degraded", primary="corrupt",
                                            replica="verified", action="restore_primary"))
        self.primary.unlink()
        self.assertEqual(self.audit()["primary"], "missing")
        self.assertEqual(self.backup.read_bytes(), self.raw)

    def test_versions_and_replacement_at_new_location(self):
        self.save(self.backup, "b")
        self.assertEqual(self.audit()["replica"], "different_collection")
        self.backup.write_bytes(self.raw.replace(b"a"*64, b"c"*64))
        self.assertEqual(self.audit()["replica"], "digest_mismatch")
        old = self.backup
        old.write_bytes(b"broken")
        self.assertEqual(self.audit()["replica"], "corrupt")
        self.backup = old.with_name("fresh")
        self.create()
        self.assertEqual(self.audit()["status"], "ready")
        self.assertEqual(old.read_bytes(), b"broken")
        self.assertEqual(self.primary.read_bytes(), self.raw)
        self.pins = self.pins[0], "0"*64
        self.assertEqual(self.audit()["status"], "unavailable")

    def test_alias_and_access_boundaries(self):
        os.link(self.primary, self.backup)
        self.assertEqual(self.audit()["replica"], "alias")
        self.backup.unlink()
        self.backup.symlink_to(self.primary.absolute())
        self.assertEqual(self.audit()["replica"], "restricted")
        self.backup.unlink()
        self.create()
        self.backup.chmod(0o644)
        self.assertEqual(self.audit()["action"], "check_access")
        self.backup.chmod(0o600)
        with patch("jjamtong.tools.evidence_web.flow_store._read", side_effect=PermissionError) as read:
            self.assertEqual(self.audit(), dict(status="unavailable", primary="restricted",
                                                replica="not_attempted", action="check_access"))
            read.assert_called_once()
        self.assertEqual(self.audit()["status"], "ready")
