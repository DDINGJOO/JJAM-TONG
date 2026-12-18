from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


class MergedAuditCheckpointTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.target = self.root / "pending"
        self.refs = ["%08d-0000-4000-8000-000000000000" % i for i in range(3)]
        self.rows = audit_outbox_sample(self.refs)
        self.pins = [self.save("a", self.rows[:2]), self.save("b", self.rows[1:])]

    def save(self, name, rows):
        path = self.root / name
        batch = dict(status="ready", records=rows, duplicate=[], conflict=[])
        return path, FlowStore(path).save_audit_outbox(batch, allowed_refs=self.refs)

    def checkpoint(self, **changes):
        args = dict(pins=self.pins, audits=self.rows, received=[], allowed_refs=self.refs)
        return FlowStore(self.target).checkpoint_merged_audit_outbox(**dict(args, **changes))

    def test_restart_only_rechecks_pending_records(self):
        saved = self.checkpoint(received=self.rows[:1])
        self.assertEqual(saved, dict(status="saved", digest=sha256(self.target.read_bytes()).hexdigest()))
        self.assertEqual(self.checkpoint(received=self.rows[:1]), saved)

        def reopen(**changes):
            args = dict(digest=saved["digest"], audits=self.rows[1:], received=[],
                        allowed_refs=self.refs[1:])
            return FlowStore(self.target).resume_audit_outbox(**dict(args, **changes))

        self.assertEqual(reopen(), dict(status="ready", records=self.rows[1:], duplicate=[], conflict=[]))
        self.assertEqual(reopen(received=self.rows[:2])["records"], self.rows[2:])
        self.assertEqual(reopen(received=self.rows)["status"], "matched")
        self.assertEqual(reopen(allowed_refs=self.refs[2:]), {"status": "restricted"})
        self.assertEqual(reopen(digest=self.pins[0][1]), {"status": "unknown"})
        self.assertEqual(reopen(audits=self.rows[2:]), {"status": "unknown"})
        changed = [dict(self.rows[1], atUnix=88), self.rows[2]]
        self.assertEqual(reopen(audits=changed, received=self.rows), {"status": "unknown"})

    def test_no_publication_for_incomplete_or_disputed_merge(self):
        changed = dict(self.rows[1], decision="unavailable")
        other = self.save("other", [changed])
        for status, changes in [
            ("partial", dict(pins=self.pins + [other])),
            ("partial", dict(audits=self.rows[::2] + [changed])),
            ("partial", dict(received=[changed])),
            ("partial", dict(received=self.rows[:1] * 2)),
            ("matched", dict(received=self.rows)),
            ("restricted", dict(allowed_refs=self.refs[:2])),
            ("unknown", dict(audits=self.rows[:2])),
            ("unknown", dict(received=None)),
        ]:
            self.assertEqual(self.checkpoint(**changes), {"status": status})
            self.assertFalse(self.target.exists())
        other[0].write_bytes(b"{")
        self.assertEqual(self.checkpoint(pins=self.pins + [other]), {"status": "unknown"})
        self.assertFalse(self.target.exists())
        for path, pin in self.pins:
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), pin)

    def test_short_write_retry_and_no_replacement(self):
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", return_value=1):
            with self.assertRaises(OSError):
                self.checkpoint()
        self.assertEqual(set(self.root.iterdir()), {path for path, _ in self.pins})
        saved = self.checkpoint()
        with self.assertRaises(ValueError):
            self.checkpoint(received=self.rows[:1])
        self.assertEqual(sha256(self.target.read_bytes()).hexdigest(), saved["digest"])
        self.target = self.pins[0][0]
        with self.assertRaises(ValueError):
            self.checkpoint(received=self.rows[2:])
        for path, pin in self.pins:
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), pin)
