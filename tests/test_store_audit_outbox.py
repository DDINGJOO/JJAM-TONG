from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore, prepare_audit_redelivery


def audit_outbox_sample(refs):
    return [dict(auditRef=ref, atUnix=10 + i, revisionSha256="d" * 64, decision="released")
            for i, ref in enumerate(refs)]


class AuditOutboxTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "batch"
        self.refs = ["%08d-0000-4000-8000-000000000000" % i for i in range(2)]
        self.rows = audit_outbox_sample(self.refs)
        selection = dict(status="partial", missing=self.refs, duplicate=[], conflict=[])
        self.ready = prepare_audit_redelivery(selection, self.rows, [], allowed_refs=self.refs)
        self.digest = FlowStore(self.path).save_audit_outbox(self.ready, allowed_refs=self.refs)

    def resume(self, **changes):
        args = dict(digest=self.digest, audits=self.rows, received=[], allowed_refs=self.refs)
        return FlowStore(self.path).resume_audit_outbox(**dict(args, **changes))

    def test_resume_rechecks_current_receipts(self):
        first, second = self.rows
        self.assertEqual(self.resume(), self.ready)
        self.assertEqual(self.resume(received=[first]), dict(self.ready, records=[second]))
        self.assertEqual(self.resume(received=self.rows), dict(self.ready, status="matched", records=[]))
        self.assertEqual(self.resume(received=[dict(first, atUnix=99)]),
                         dict(self.ready, status="partial", conflict=self.refs[:1], records=[second]))
        self.assertEqual(self.resume(), self.ready)

    def test_current_scope_and_originals(self):
        for allowed in (None, [], self.refs[:1]):
            self.assertEqual(self.resume(allowed_refs=allowed), {"status": "restricted"})
        changed = [dict(self.rows[0], revisionSha256="e" * 64), self.rows[1]]
        for source in (None, self.rows[:1], changed, self.rows * 2):
            self.assertEqual(self.resume(audits=source, received=self.rows), {"status": "unknown"})
        self.assertEqual(self.resume(received=None), {"status": "unknown"})

    def test_pin_damage_and_version(self):
        raw = self.path.read_bytes()
        self.assertEqual(self.digest, sha256(raw).hexdigest())
        self.assertEqual(self.resume(digest="0" * 64), {"status": "unknown"})
        future = raw.replace(b"audit-outbox.v1", b"audit-outbox.v2")
        self.path.write_bytes(future)
        self.assertEqual(self.resume(digest=sha256(future).hexdigest()), {"status": "unsupported"})
        self.path.write_bytes(raw[:-1])
        self.assertEqual(self.resume(), {"status": "unknown"})

    def test_failed_publication_and_retry(self):
        other = FlowStore(self.path.with_name("next"))
        batch = dict(self.ready, records=self.rows[1:])
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", return_value=1):
            with self.assertRaises(OSError):
                other.save_audit_outbox(batch, allowed_refs=self.refs)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.resume(), self.ready)
        digest = other.save_audit_outbox(batch, allowed_refs=self.refs)
        self.assertEqual(digest, other.save_audit_outbox(batch, allowed_refs=self.refs))
        self.assertEqual(FlowStore(other.path).resume_audit_outbox(
            digest, self.rows, [], allowed_refs=self.refs), batch)
        with self.assertRaises(ValueError):
            FlowStore(self.path).save_audit_outbox(batch, allowed_refs=self.refs)
        self.assertEqual(self.resume(), self.ready)

    def test_only_ready_allowed_batches(self):
        for candidate in (None, dict(self.ready, records=[]), dict(self.ready, status="partial"),
                          dict(self.ready, records=[dict(self.rows[0], body="hidden")])):
            with self.assertRaises(ValueError):
                FlowStore(self.path.with_name("bad")).save_audit_outbox(candidate, allowed_refs=self.refs)
        with self.assertRaises(ValueError):
            FlowStore(self.path.with_name("bad")).save_audit_outbox(self.ready, allowed_refs=[])
