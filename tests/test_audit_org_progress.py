from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _scope(batch, pin, org):
    return dict(org=org, partition_digest=pin, batch=batch, allowed_orgs=[org],
                allowed_refs=[row["auditRef"] for row in batch["records"]])


def _receipt(scope, row):
    return dict(organization=scope["org"], partitionSha256=scope["partition_digest"], record=row)


def progress_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_checkpoint"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic recovery")
    scope = _scope(prior["restarted"], prior["partitionSha256"], "west")
    receipts = [_receipt(scope, r) for r in scope["batch"]["records"]]
    with TemporaryDirectory(dir=".") as directory:
        first, final = Path(directory) / "first", Path(directory) / "final"
        saved = FlowStore(first).audit_org_checkpoint(**scope, received=[])
        if saved != prior["saved"]:
            raise ValueError("initial checkpoint mismatch")

        def advance(**changes):
            args = dict(scope, checkpoint_digest=saved["digest"], receipts=receipts)
            return FlowStore(first).advance_audit_org_checkpoint(final, **dict(args, **changes))

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = advance()
        restarted = FlowStore(first).audit_org_checkpoint(**scope, checkpoint_digest=saved["digest"])
        if failure.get("reason") != "write_error" or final.exists() or restarted != prior["restarted"]:
            raise ValueError("failed progress changed the previous checkpoint")
        retry = advance()
        if retry != prior["retry"]:
            raise ValueError("completion checkpoint mismatch")
        completed = FlowStore(final).audit_org_checkpoint(**scope, checkpoint_digest=retry["digest"])
        if completed != prior["synthetic"] or completed["status"] != "matched":
            raise ValueError("completion did not survive restart")
        return dict(origin="synthetic", partitionSha256=prior["partitionSha256"], saved=saved,
                    restarted=restarted, failure=failure, retry=retry, synthetic=completed,
                    revoked=advance(allowed_refs=[]), missing=advance(checkpoint_digest=None),
                    other=advance(receipts=[dict(receipts[0], organization="east")]))


class AuditProgressTest(unittest.TestCase):
    def test_cumulative_recovery(self):
        scope = _scope(_batch([7, 11, 17, 23]), "a"*64, "north")
        rows = scope["batch"]["records"]
        a, b, c, d = [_receipt(scope, row) for row in rows]
        with TemporaryDirectory(dir=".") as directory:
            first, second, final = [Path(directory) / name for name in ("first", "second", "final")]
            start = FlowStore(first).audit_org_checkpoint(**scope, received=[rows[2]])
            next_pin = FlowStore(first).advance_audit_org_checkpoint(
                second, **scope, checkpoint_digest=start["digest"], receipts=[d, c, b, d])
            self.assertEqual((3, 1), (next_pin["received"], next_pin["remaining"]))
            pin = next_pin["digest"]
            pending = FlowStore(second).audit_org_checkpoint(**scope, checkpoint_digest=pin)
            self.assertEqual(pending["records"], rows[:1])
            original = second.read_bytes()

            def update(**changes):
                args = dict(scope, checkpoint_digest=pin, receipts=[a, b], destination=final)
                return FlowStore(second).advance_audit_org_checkpoint(**dict(args, **changes))

            for changes in (dict(checkpoint_digest=None), dict(checkpoint_digest=start["digest"]),
                            dict(destination=second), dict(receipts=[]),
                            dict(receipts=[a, dict(b, organization="south")]),
                            dict(receipts=[dict(a, partitionSha256="b"*64)]),
                            dict(receipts=[a, dict(a, record=dict(rows[0], atUnix=-1))])):
                self.assertEqual(update(**changes), dict(status="unknown"))
            self.assertEqual(update(allowed_orgs=[]), dict(status="restricted"))
            self.assertEqual(update(allowed_refs=scope["allowed_refs"][:1]), dict(status="restricted"))
            with patch.object(FlowStore, "_publish", side_effect=OSError):
                self.assertEqual(update()["reason"], "write_error")
            self.assertFalse(final.exists())
            self.assertEqual(second.read_bytes(), original)
            retry = update()
            self.assertEqual(retry, update())
            replay = FlowStore(final).audit_org_checkpoint(**scope, checkpoint_digest=retry["digest"])
            self.assertEqual(replay["status"], "matched")
            self.assertEqual(replay["records"], [])
            second.write_bytes(original + b" ")
            self.assertEqual(update(), dict(status="unknown"))

    def test_previous_checkpoint(self):
        from tests.test_audit_org_checkpoint import checkpoint_sample
        batch = _batch([1, 2])
        prior = dict(origin="synthetic", restarted=batch, synthetic=batch,
                     west=dict(status="saved", count=2, digest="1"*64),
                     east=dict(status="saved", count=1, digest="2"*64))
        checkpoint = checkpoint_sample(dict(parallel=dict(pm_ops_audit_org_recovery=prior)))
        result = progress_sample(dict(parallel=dict(pm_ops_audit_org_checkpoint=checkpoint)))
        self.assertEqual(result["synthetic"]["status"], "matched")
        self.assertEqual(result["revoked"], dict(status="restricted"))
        for key in ("other", "missing"):
            self.assertEqual(result[key], dict(status="unknown"))
