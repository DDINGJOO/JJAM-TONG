from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_anchor_receipt import _anchor
from tests.test_audit_org_progress import _receipt, _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def anchor_retire_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_anchor_receipt"]
    scope, pending = prior["scope"], prior["previous"]
    if prior["origin"] != "synthetic" or len(pending["records"]) != 1:
        raise ValueError("expected synthetic receipt")
    with TemporaryDirectory(dir=".") as directory:
        source, final, old, marker = [Path(directory) / name for name in
                                      ("anchor", "final", "backup", "retired")]
        anchor = _anchor(source, scope, pending)
        receipt = dict(_receipt(scope, pending["records"][0]), anchorSha256=anchor["digest"])
        completed = FlowStore(source).audit_anchor_receipt(
            final, **scope, anchor_digest=anchor["digest"], receipt=receipt)
        if anchor != prior["anchor"] or completed != prior["retry"] or completed["remaining"]:
            raise ValueError("receipt mismatch")
        backup = FlowStore(old).audit_org_checkpoint(**scope, received=[
            r for r in scope["batch"]["records"] if r not in pending["records"]])
        args = dict(scope, checkpoint_digest=completed["digest"], publish=True)
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = FlowStore(final).audit_anchor_retire(marker, **args)
        restored = FlowStore(final).audit_org_checkpoint(**scope, checkpoint_digest=completed["digest"])
        if marker.exists() or failure.get("reason") != "write_error" or restored != prior["restarted"]:
            raise ValueError("retirement changed checkpoint")
        saved = FlowStore(final).audit_anchor_retire(marker, **args)
        original = FlowStore(old).audit_org_checkpoint(**scope, checkpoint_digest=backup["digest"])
        guard = dict(scope, checkpoint_digest=backup["digest"], marker_digest=saved["digest"])
        restarted = FlowStore(old).audit_anchor_retire(marker, **guard)
        revoked = FlowStore(old).audit_anchor_retire(marker, **dict(guard, allowed_refs=[]))
        if original != pending or restarted != dict(status="retired", records=[]) or revoked != dict(status="restricted"):
            raise ValueError("restored backup replay guard failed")
        return dict(origin="synthetic", scope=scope, backup=backup, failure=failure, restored=restored,
                    saved=saved, restarted=restarted, revoked=revoked, actual="unverified")


class AuditRetirementTest(unittest.TestCase):
    def test_receipt_replay(self):
        batch = _batch([2, 7])
        scope = _scope(batch, "a"*64, "north")
        pending = dict(batch, records=batch["records"][1:])
        with TemporaryDirectory(dir=".") as directory:
            anchor = _anchor(Path(directory)/"anchor", scope, pending)
            retry = FlowStore(Path(directory)/"received").audit_org_checkpoint(
                **scope, received=batch["records"])
        prior = dict(origin="synthetic", scope=scope, previous=pending, anchor=anchor,
                     retry=retry, restarted=dict(status="matched", records=[], duplicate=[], conflict=[]))
        result = anchor_retire_sample(dict(parallel=dict(pm_ops_audit_anchor_receipt=prior)))
        self.assertEqual(result["backup"]["remaining"], 1)

    def test_scope_and_missing_trust(self):
        batch = _batch([3, 13])
        scope = _scope(batch, "b"*64, "south")
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            marker = root / "marker"
            initial = FlowStore(root / "initial")
            old = initial.audit_org_checkpoint(**scope, received=[])
            guarded = dict(scope, checkpoint_digest=old["digest"])
            self.assertEqual(initial.audit_anchor_retire(marker, **guarded, publish=True),
                             dict(status="unavailable", reason="pending_receipts"))
            self.assertFalse(marker.exists())
            final = FlowStore(root / "complete")
            done = final.audit_org_checkpoint(**scope, received=batch["records"])
            saved = final.audit_anchor_retire(marker, **scope, checkpoint_digest=done["digest"], publish=True)
            pin = saved["digest"]
            for row in batch["records"]:
                self.assertNotIn(row["auditRef"], marker.read_text())
            for i, other in enumerate((_scope(_batch([3, 14]), "b"*64, "south"),
                                       _scope(batch, "c"*64, "south"), _scope(batch, "b"*64, "north"))):
                peer = FlowStore(root / str(i))
                backup = peer.audit_org_checkpoint(**other, received=[])
                self.assertEqual(peer.audit_anchor_retire(marker, **other, checkpoint_digest=backup["digest"],
                                                          marker_digest=pin), dict(status="unknown"))
            for change in (dict(marker_digest=None), dict(marker_digest="d"*64), dict(checkpoint_digest=None)):
                args = dict(guarded, marker_digest=pin)
                self.assertEqual(initial.audit_anchor_retire(marker, **dict(args, **change)), dict(status="unknown"))
            marker.write_bytes(b"broken")
            self.assertEqual(initial.audit_anchor_retire(marker, **guarded, marker_digest=pin), dict(status="unknown"))
