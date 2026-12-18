import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_pair_rotation import _generation
from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _inputs(root, batch):
    index, args, pair, saved = _generation(root, batch)
    params = {k: v for k, v in args.items() if not k.startswith("next_")}
    params["completion_path"] = root / "completion"
    return index, params, pair, saved


def completion_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_fallback_checkpoint"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic checkpoint")
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        index, params, pair, saved = _inputs(root, prior["synthetic"])
        reopened = FlowStore(index).resume_audit_pair(
            params["digest"], params["primary_path"], params["replica_path"],
            params["audits"], [], allowed_refs=params["allowed_refs"])
        if pair != prior["pair"] or saved != prior["saved"] or reopened != prior["restarted"]:
            raise ValueError("checkpoint mismatch")
        originals = {p: p.read_bytes() for p in root.iterdir()}
        # Simulate a receiver snapshot only within this synthetic exercise.
        receipts = [dict(row) for row in reversed(params["audits"])]

        def check(received, publish=True, **changes):
            return FlowStore(index).audit_checkpoint_completion(
                received=received, publish=publish, **dict(params, **changes))

        missing = check(None)
        partial = check(receipts[:-1])
        duplicate = check(receipts + receipts[:1])
        conflict = check([dict(receipts[0], atUnix=receipts[0]["atUnix"] ^ 1)] + receipts[1:])
        access = check(receipts, allowed_refs=[])
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = check(receipts)
        if (failure.get("reason") != "write_error" or params["completion_path"].exists()
                or originals != {p: p.read_bytes() for p in originals}):
            raise ValueError("failed publication changed checkpoint")
        completed = check(receipts)
        restarted = check(receipts[::-1], publish=False)
        if (completed["status"] != "complete" or restarted != completed
                or originals != {p: p.read_bytes() for p in originals}):
            raise ValueError("completion restart mismatch")
        return dict(origin="synthetic", synthetic=prior["synthetic"], pair=pair, saved=saved,
                    missing=missing, partial=partial, duplicate=duplicate, conflict=conflict,
                    access=access,
                    failure=failure, completed=completed, restarted=restarted)


class CompletionTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        refs = ["%08d-0000-4000-8000-000000000000" % i for i in range(3)]
        self.rows = audit_outbox_sample(refs)
        self.receipts = audit_outbox_sample(refs)
        self.batch = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        self.index, self.params, self.pair, self.saved = _inputs(Path(directory.name), self.batch)
        self.marker = self.params["completion_path"]

    def check(self, **changes):
        params = dict(self.params, received=self.receipts)
        return FlowStore(self.index).audit_checkpoint_completion(**dict(params, **changes))

    def test_completion_and_restart(self):
        self.assertEqual(self.check()["reason"], "invalid_completion")
        completed = self.check(publish=True)
        self.assertEqual(completed["status"], "complete")
        self.assertFalse(completed["redeliveryRequired"])
        self.assertEqual(set(json.loads(self.marker.read_bytes())),
                         {"schema", "manifestSha256", "receiptsSha256"})
        self.assertEqual(self.check(received=self.receipts[::-1]), completed)
        self.assertEqual(self.check(publish=True)["reason"], "occupied")
        self.assertEqual(self.check(allowed_refs=self.params["allowed_refs"][1:]), {"status": "restricted"})
        self.assertEqual(self.check(received=None), {"status": "unknown"})
        self.assertEqual(self.check(digest="0" * 64)["reason"], "invalid_manifest")
        self.marker.write_bytes(b"changed")
        self.assertEqual(self.check()["reason"], "completion_mismatch")

    def test_reject_incomplete_or_mixed_batch(self):
        extra = audit_outbox_sample(["abcdef12-0000-4000-8000-000000000000"])
        for receipts in ([], self.receipts[:1], self.receipts * 2, extra,
                         [dict(row, atUnix=42) for row in self.receipts]):
            self.assertEqual(self.check(received=receipts, publish=True), {"status": "partial"})
        self.assertEqual(self.check(received=self.receipts + extra, publish=True)["reason"], "different_batch")
        self.params["replica_path"].write_bytes(b"changed")
        self.assertEqual(self.check(publish=True)["reason"], "incomplete_pair")
        self.assertFalse(self.marker.exists())

    def test_rehearse_write_failure_then_retry(self):
        restarted = FlowStore(self.index).resume_audit_pair(
            self.saved["digest"], self.params["primary_path"], self.params["replica_path"],
            self.rows, [], allowed_refs=self.params["allowed_refs"])
        prior = dict(origin="synthetic", synthetic=self.batch, pair=self.pair,
                     saved=self.saved, restarted=restarted)
        evidence = dict(parallel=dict(pm_ops_audit_fallback_checkpoint=prior))
        result = completion_sample(evidence)
        self.assertEqual(result["failure"]["reason"], "write_error")
        self.assertEqual(result["completed"], result["restarted"])
        prior["restarted"]["verifiedCopies"] = 1
        with self.assertRaises(ValueError):
            completion_sample(evidence)
