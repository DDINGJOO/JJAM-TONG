from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def reconcile_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_progress"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic progress")
    scope = _scope(prior["restarted"], prior["partitionSha256"], "west")
    with TemporaryDirectory(dir=".") as directory:
        left, right, target = [Path(directory) / name for name in ("initial", "complete", "merged")]
        saved = FlowStore(left).audit_org_checkpoint(**scope, received=[])
        complete = FlowStore(right).audit_org_checkpoint(**scope, received=scope["batch"]["records"])
        if saved != prior["saved"] or complete != prior["retry"]:
            raise ValueError("progress pins changed")
        originals = left.read_bytes(), right.read_bytes()

        def merge(**changes):
            args = dict(scope, checkpoint_digest=saved["digest"], peer_digest=complete["digest"])
            return FlowStore(left).reconcile_audit_org_checkpoints(right, target, **dict(args, **changes))

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = merge()
        if (failure.get("reason") != "write_error" or target.exists()
                or originals != (left.read_bytes(), right.read_bytes())):
            raise ValueError("failed merge changed source checkpoints")
        retry = merge()
        if retry != complete:
            raise ValueError("merge lost receipts")
        result = FlowStore(target).audit_org_checkpoint(**scope, checkpoint_digest=retry["digest"])
        if result != prior["synthetic"] or result["status"] != "matched":
            raise ValueError("merged checkpoint did not survive restart")
        return dict(origin="synthetic", partitionSha256=prior["partitionSha256"], saved=saved,
                    restarted=prior["restarted"], complete=complete, failure=failure, retry=retry,
                    synthetic=result, revoked=merge(allowed_refs=[]), missing=merge(peer_digest=None))


class ReconcileTest(unittest.TestCase):
    def test_partial_branches(self):
        scope = _scope(_batch([4, 9, 12, 17]), "a"*64, "north")
        rows = scope["batch"]["records"]
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            left, right, target = [root / name for name in ("left", "right", "target")]
            a = FlowStore(left).audit_org_checkpoint(**scope, received=rows[:2])["digest"]
            b = FlowStore(right).audit_org_checkpoint(**scope, received=rows[1:3])["digest"]
            originals = left.read_bytes(), right.read_bytes()

            def merge(**changes):
                args = dict(scope, checkpoint_digest=a, peer_digest=b, peer_path=right, destination=target)
                return FlowStore(left).reconcile_audit_org_checkpoints(**dict(args, **changes))

            for changes in (dict(peer_digest=None), dict(checkpoint_digest=None), dict(peer_digest=a),
                            dict(destination=right), dict(destination=left)):
                self.assertEqual(merge(**changes), dict(status="unknown"))
            for change in (dict(org="south", allowed_orgs=["south"]), dict(partition_digest="b"*64)):
                other = root / next(iter(change))
                pin = FlowStore(other).audit_org_checkpoint(**dict(scope, **change), received=rows)["digest"]
                self.assertEqual(merge(peer_digest=pin, peer_path=other), dict(status="unknown"))
            self.assertEqual(merge(allowed_orgs=[]), dict(status="restricted"))
            self.assertEqual(merge(allowed_refs=scope["allowed_refs"][1:]), dict(status="restricted"))
            with patch.object(FlowStore, "_publish", side_effect=OSError):
                self.assertEqual(merge()["reason"], "write_error")
            self.assertFalse(target.exists())
            self.assertEqual(originals, (left.read_bytes(), right.read_bytes()))
            merged = merge()
            reverse = FlowStore(right).reconcile_audit_org_checkpoints(
                left, root / "reverse", **scope, checkpoint_digest=b, peer_digest=a)
            self.assertEqual(merged, reverse)
            self.assertEqual((merged["received"], merged["remaining"]), (3, 1))
            result = FlowStore(target).audit_org_checkpoint(**scope, checkpoint_digest=merged["digest"])
            self.assertEqual(result["records"], rows[3:])
            right.write_bytes(originals[1] + b" ")
            self.assertEqual(merge(), dict(status="unknown"))
            self.assertEqual(merge(destination=root / "reverse"), dict(status="unknown"))

    def test_previous_progress(self):
        batch = _batch([2, 8])
        scope = _scope(batch, "d"*64, "west")
        with TemporaryDirectory(dir=".") as directory:
            initial = FlowStore(Path(directory) / "initial").audit_org_checkpoint(**scope, received=[])
            end = FlowStore(Path(directory) / "end")
            final = end.audit_org_checkpoint(**scope, received=batch["records"])
            prior = dict(origin="synthetic", restarted=batch, partitionSha256=scope["partition_digest"],
                         saved=initial, retry=final,
                         synthetic=end.audit_org_checkpoint(**scope, checkpoint_digest=final["digest"]))
            result = reconcile_sample(dict(parallel=dict(pm_ops_audit_org_progress=prior)))
            self.assertEqual(result["synthetic"]["status"], "matched")
            self.assertEqual(result["revoked"], dict(status="restricted"))
            self.assertEqual(result["missing"], dict(status="unknown"))
