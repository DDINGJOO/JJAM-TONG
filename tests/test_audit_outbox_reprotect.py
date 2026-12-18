from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


class ReprotectTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.source, self.primary, self.backup = (root / n for n in ("source", "main", "copy"))
        self.refs = ["%08d-0000-4000-8000-000000000000" % i for i in range(3)]
        self.rows = audit_outbox_sample(self.refs)
        batch = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        self.pin = FlowStore(self.source).save_audit_outbox(batch, allowed_refs=self.refs)

    def protect(self, **changes):
        args = dict(primary_path=self.primary, replica_path=self.backup, digest=self.pin,
                    audits=self.rows, received=self.rows[:1], allowed_refs=self.refs)
        return FlowStore(self.source).reprotect_audit_outbox(**dict(args, **changes))

    def test_second_loss_and_later_receipt(self):
        pair = self.protect()
        self.assertEqual(pair["status"], "protected")
        self.assertFalse(self.primary.samefile(self.backup))
        self.assertNotEqual(pair["digest"], self.pin)
        for key, path in (("digest", self.primary), ("replicaDigest", self.backup)):
            self.assertEqual(pair[key], sha256(path.read_bytes()).hexdigest())
            ready = FlowStore(path).resume_audit_outbox(
                pair[key], self.rows[1:], [], allowed_refs=self.refs[1:])
            self.assertEqual(ready["records"], self.rows[1:])
        self.primary.unlink()
        again = self.primary.with_name("again")
        recovery = FlowStore(self.primary).recover_audit_outbox(
            self.backup, again, pair["digest"], self.rows[1:], self.rows[1:2],
            allowed_refs=self.refs[1:])
        self.assertEqual(recovery["status"], "recovered")
        ready = FlowStore(again).resume_audit_outbox(
            recovery["digest"], self.rows[2:], [], allowed_refs=self.refs[2:])
        self.assertEqual(ready["records"], self.rows[2:])

    def test_recheck_before_publication(self):
        changed = dict(self.rows[0], atUnix=90)
        for status, changes in [
            ("matched", dict(received=self.rows)),
            ("restricted", dict(allowed_refs=self.refs[1:])),
            ("partial", dict(received=[changed])),
            ("partial", dict(audits=[changed] + self.rows[1:])),
            ("unknown", dict(received=None)),
            ("unknown", dict(digest="0" * 64)),
        ]:
            self.assertEqual(self.protect(**changes), dict(status=status))
            self.assertFalse(self.primary.exists())
            self.assertFalse(self.backup.exists())

    def test_independent_paths(self):
        self.assertEqual(self.protect(primary_path=self.source)["reason"], "alias")
        self.assertEqual(self.protect(replica_path=self.primary)["reason"], "alias")
        os.link(self.source, self.backup)
        self.assertEqual(self.protect(received=[])["reason"], "alias")
        self.assertFalse(self.primary.exists())
        self.assertEqual(sha256(self.source.read_bytes()).hexdigest(), self.pin)

    def test_interrupted_pair_and_retry(self):
        write = os.write

        def interrupt(fd, raw):
            if self.primary.exists():
                raise OSError("second write")
            return write(fd, raw)

        with patch("jjamtong.tools.evidence_web.flow_store.os.write", side_effect=interrupt):
            self.assertEqual(self.protect(), dict(status="unavailable", reason="write_error"))
        self.assertFalse(self.backup.exists())
        first = self.primary.read_bytes()
        self.assertEqual(self.protect(received=[])["reason"], "publication_conflict")
        self.assertFalse(self.backup.exists())
        pin = sha256(first).hexdigest()
        self.assertEqual(self.protect(), dict(status="protected", digest=pin, replicaDigest=pin))
        self.assertEqual(self.primary.read_bytes(), first)
        self.assertEqual(self.backup.read_bytes(), first)
        self.assertEqual(sha256(self.source.read_bytes()).hexdigest(), self.pin)
