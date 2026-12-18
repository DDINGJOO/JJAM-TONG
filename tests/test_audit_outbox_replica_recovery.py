from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


class AuditOutboxReplicaTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.primary = self.root / "merged"
        self.replica = self.root / "backup"
        self.target = self.root / "recovered"
        self.refs = ["%08d-0000-4000-8000-000000000000" % i for i in range(3)]
        self.rows = audit_outbox_sample(self.refs)
        batch = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        self.digest = FlowStore(self.replica).save_audit_outbox(batch, allowed_refs=self.refs)
        self.assertEqual(self.digest, FlowStore(self.primary).save_audit_outbox(
            batch, allowed_refs=self.refs))

    def recover(self, **changes):
        args = dict(replica_path=self.replica, destination_path=self.target, digest=self.digest,
                    audits=self.rows, received=self.rows[1:2], allowed_refs=self.refs)
        return FlowStore(self.primary).recover_audit_outbox(**dict(args, **changes))

    def test_loss_restart_and_receipts(self):
        self.assertEqual(self.recover()["reason"], "primary_verified")
        self.primary.unlink()
        self.assertEqual(self.recover(received=self.rows), {"status": "matched"})
        self.assertFalse(self.target.exists())
        result = self.recover()
        self.assertEqual(result, dict(status="recovered", primaryFailure="missing",
                                      digest=sha256(self.target.read_bytes()).hexdigest()))
        self.assertFalse(self.primary.exists())
        reopened = FlowStore(self.target).resume_audit_outbox(
            result["digest"], self.rows[::2], [], allowed_refs=self.refs[::2])
        self.assertEqual(reopened, dict(status="ready", records=self.rows[::2],
                                        duplicate=[], conflict=[]))
        self.assertEqual(self.recover(received=[])["reason"], "occupied")
        self.assertEqual(sha256(self.target.read_bytes()).hexdigest(), result["digest"])

    def test_no_partial_publication(self):
        self.primary.write_bytes(b"{")
        changed = dict(self.rows[1], atUnix=77)
        for status, args in [
            ("restricted", dict(allowed_refs=self.refs[::2])),
            ("partial", dict(received=[changed])),
            ("partial", dict(received=self.rows[:1] * 2)),
            ("partial", dict(audits=self.rows[::2] + [changed])),
            ("unknown", dict(audits=self.rows[::2])),
            ("unknown", dict(received=None)),
        ]:
            self.assertEqual(self.recover(**args), {"status": status})
            self.assertFalse(self.target.exists())
        self.assertEqual(self.recover(digest="0" * 64)["reason"], "unverified_replica")
        self.replica.write_bytes(b"{")
        self.assertEqual(self.recover(), dict(status="unavailable", reason="unverified_replica",
                                              primaryFailure="digest_mismatch"))
        self.assertFalse(self.target.exists())

    def test_unrecognized_version_and_aliases(self):
        self.primary.unlink()
        self.assertEqual(self.recover(destination_path=self.primary)["reason"], "alias")
        self.assertEqual(self.recover(destination_path=self.replica)["reason"], "alias")
        os.link(self.replica, self.primary)
        self.assertEqual(self.recover()["reason"], "alias")
        self.primary.unlink()
        future = self.replica.read_bytes().replace(b"audit-outbox.v1", b"audit-outbox.v2")
        self.replica.write_bytes(future)
        self.assertEqual(self.recover(digest=sha256(future).hexdigest()), {"status": "unsupported"})
        self.assertFalse(self.target.exists())

    def test_interrupted_write_preserves_both_inputs(self):
        self.primary.write_bytes(b"damaged")
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", return_value=1):
            self.assertEqual(self.recover(), dict(status="unavailable", reason="write_error"))
        self.assertEqual(set(self.root.iterdir()), {self.primary, self.replica})
        result = self.recover()
        self.assertEqual(result["status"], "recovered")
        self.assertEqual(result["primaryFailure"], "digest_mismatch")
        self.assertEqual(self.primary.read_bytes(), b"damaged")
        self.assertEqual(sha256(self.replica.read_bytes()).hexdigest(), self.digest)
