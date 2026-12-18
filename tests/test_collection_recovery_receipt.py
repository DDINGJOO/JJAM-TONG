from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class CollectionRecoveryReceiptTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.source = root / "collection"
        self.prior = root / "prior"
        (root / "copies").mkdir()
        self.target = root / "copies" / "snapshot"
        self.receipt = root / "completion"
        self.data = dict(status="matched", buildSha256="1"*64, sourceSha256="2"*64,
                         logSha256="3"*64, matchedSpans=1, mismatchedSpans=0,
                         rejectedBatches=0, conflictingSpans=0,
                         traces=[dict(traceSha256="4"*64, spanCount=1,
                                      startUnixNano="17", endUnixNano="25")])
        self.collect()
        self.store_pin = FlowStore(self.prior).save(self.source, self.pin)
        self.before = self.prior.read_bytes()

    def collect(self):
        self.source.write_text(json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                                               previous=None, evidence=self.data)))
        self.source.chmod(0o600)
        self.pin = sha256(self.source.read_bytes()).hexdigest()

    def recover(self, *, read=False, **kwargs):
        store = FlowStore(self.target)
        action = store.read_collection_recovery if read else store.recover_collection
        grant = (self.source, self.target, self.receipt, self.pin, self.store_pin)
        kwargs.setdefault("allowed_recoveries", {grant})
        return action(self.source, self.receipt, self.pin, self.store_pin, **kwargs)

    def test_fresh_reader_and_identical_retry(self):
        self.assertEqual(self.recover(read=True)["status"], "store-missing")
        self.assertFalse(self.target.exists())
        result = self.recover()
        raw = self.receipt.read_bytes()
        self.assertEqual(json.loads(raw), dict(schema="jjamtong.collection-recovery.v1",
                                               collectionSha256=self.pin, storeSha256=self.store_pin))
        self.assertEqual(result, dict(status="complete", receiptSha256=sha256(raw).hexdigest(),
                                      collectionSha256=self.pin, storeSha256=self.store_pin))
        self.assertEqual(self.target.read_bytes(), self.before)
        with patch.object(FlowStore, "_publish", side_effect=AssertionError):
            self.assertEqual(self.recover(read=True), result)
            self.assertEqual(self.recover(), result)
        self.target.write_bytes(b"damaged")
        self.assertEqual(self.recover(read=True)["status"], "store-conflict")
        self.assertEqual(self.receipt.read_bytes(), raw)
        self.assertEqual(self.prior.read_bytes(), self.before)

    def test_missing_partial_and_wrong_pins(self):
        self.store_pin = "0"*64
        self.assertEqual(self.recover()["status"], "store-mismatch")
        self.pin = "5"*64
        self.assertEqual(self.recover()["status"], "collection-mismatch")
        self.data.update(status="partial", rejectedBatches=1)
        self.collect()
        self.assertEqual(self.recover(), dict(status="incomplete", coverage="partial"))
        self.source.unlink()
        self.assertEqual(self.recover()["status"], "collection-missing")
        self.assertFalse(self.target.exists())
        self.assertFalse(self.receipt.exists())

    def test_grant_binds_destinations_before_any_read(self):
        wrong = {(self.source, self.prior, self.receipt, self.pin, self.store_pin)}
        with patch.object(FlowStore, "_private_bytes", side_effect=AssertionError):
            for allowed in (None, wrong):
                for read in (True, False):
                    self.assertEqual(self.recover(read=read, allowed_recoveries=allowed),
                                     dict(status="restricted"))

    def test_store_and_receipt_failure_resume_independently(self):
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            self.assertEqual(self.recover()["status"], "store-retry")
        self.assertFalse(self.receipt.exists())
        with patch.object(FlowStore, "load", side_effect=OSError):
            self.assertEqual(self.recover()["status"], "store-retry")
        self.assertFalse(self.receipt.exists())
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            self.assertEqual(self.recover()["status"], "receipt-retry")
        self.assertEqual(self.recover(read=True)["status"], "receipt-missing")
        inode = self.target.stat().st_ino
        self.assertEqual(self.recover()["status"], "complete")
        self.assertEqual(self.target.stat().st_ino, inode)
        self.assertEqual(self.prior.read_bytes(), self.before)

    def test_unrelated_files_are_not_replaced(self):
        self.target.write_bytes(b"other")
        self.assertEqual(self.recover()["status"], "store-conflict")
        self.assertEqual(self.target.read_bytes(), b"other")
        self.assertFalse(self.receipt.exists())
        self.target = self.target.with_name("next")
        self.receipt.write_bytes(b"other receipt")
        self.receipt.chmod(0o600)
        self.assertEqual(self.recover()["status"], "receipt-conflict")
        self.assertEqual(self.receipt.read_bytes(), b"other receipt")
        self.assertEqual(self.prior.read_bytes(), self.before)
