from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


class AuditOutboxMergeTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.refs = ["%08d-0000-4000-8000-000000000000" % i for i in range(3)]
        self.rows = audit_outbox_sample(self.refs)
        self.pins = [self.save("first", self.rows[:2]), self.save("second", self.rows[1:])]

    def save(self, name, rows):
        batch = dict(status="ready", records=rows, duplicate=[], conflict=[])
        path = self.root / name
        return path, FlowStore(path).save_audit_outbox(batch, allowed_refs=self.refs)

    def merge(self, **changes):
        args = dict(pins=self.pins, audits=self.rows, received=[], allowed_refs=self.refs)
        return FlowStore.merge_audit_outboxes(**dict(args, **changes))

    def test_resume_in_first_seen_order_and_refresh_receipts(self):
        ready = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        self.assertEqual(self.merge(), ready)
        self.assertEqual(self.merge(pins=self.pins[::-1]), dict(ready, records=self.rows[1:] + self.rows[:1]))
        self.assertEqual(self.merge(received=self.rows[:2]), dict(ready, records=self.rows[2:]))
        self.assertEqual(self.merge(received=self.rows), dict(ready, status="matched", records=[]))
        self.assertEqual(self.merge(received=self.rows[:1] * 2),
                         dict(ready, status="partial", duplicate=self.refs[:1], records=self.rows[1:]))

    def test_disputed_saved_copy_original_or_receipt_is_never_ready(self):
        altered = dict(self.rows[1], decision="unavailable")
        expected = dict(status="partial", conflict=self.refs[1:2], duplicate=[],
                        records=self.rows[::2])
        extra = self.save("other", [altered])
        self.assertEqual(self.merge(pins=self.pins + [extra]), expected)
        self.assertEqual(self.merge(pins=[extra] + self.pins, received=self.rows[1:2]), expected)
        self.assertEqual(self.merge(received=[altered]), expected)
        self.assertEqual(self.merge(audits=self.rows[::2] + [altered]), expected)
        self.assertEqual(self.merge(pins=self.pins + [extra], received=self.rows),
                         dict(expected, records=[]))

    def test_unknown_scope_receipts_or_originals(self):
        for refs in (None, [], self.refs[:2]):
            self.assertEqual(self.merge(allowed_refs=refs), {"status": "restricted"})
        for args in (dict(audits=[]), dict(audits=self.rows[1:]), dict(received=None),
                     dict(audits=self.rows * 2), dict(pins=[]), dict(pins=[None])):
            self.assertEqual(self.merge(**args), {"status": "unknown"})

    def test_unreadable_batch_blocks_all(self):
        path, digest = self.pins[1]
        raw = path.read_bytes()
        future = raw.replace(b"audit-outbox.v1", b"audit-outbox.v2")
        path.write_bytes(future)
        self.assertEqual(self.merge(), {"status": "unknown"})
        self.assertEqual(self.merge(pins=[self.pins[0], (path, sha256(future).hexdigest())]),
                         {"status": "unsupported"})
        path.write_bytes(raw[:-1])
        self.assertEqual(self.merge(), {"status": "unknown"})
        path.unlink()
        self.assertEqual(self.merge(), {"status": "unknown"})

    def test_failed_merged_write_preserves_inputs_then_retry(self):
        ready = self.merge()
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", return_value=1):
            with self.assertRaises(OSError):
                self.save("combined", ready["records"])
        self.assertEqual(set(self.root.iterdir()), {path for path, digest in self.pins})
        self.assertEqual(self.merge(), ready)
        path, digest = self.save("combined", ready["records"])
        self.assertEqual(FlowStore(path).resume_audit_outbox(
            digest, self.rows, [], allowed_refs=self.refs), ready)
        for original, pin in self.pins:
            self.assertEqual(sha256(original.read_bytes()).hexdigest(), pin)
