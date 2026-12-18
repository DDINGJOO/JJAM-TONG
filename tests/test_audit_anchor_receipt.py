from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_activation import _pin, _setup
from tests.test_audit_org_progress import _receipt, _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _anchor(path, scope, pending):
    with TemporaryDirectory(dir=path.parent) as directory:
        root = Path(directory)
        args, markers = _setup(root, scope, pending, dict(records=[]))
        history = FlowStore(root / "history")
        saved = history.audit_org_activation(**args, sequence=0, digest=None,
                                             append_marker=markers[0]["digest"],
                                             destination=history.path)
        return history.audit_org_anchor(path, **args, **_pin(saved))


def anchor_receipt_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_anchor"]
    scope, initial = prior["scope"], prior["initial"]
    pending = initial["restored"]
    if prior["origin"] != "synthetic" or len(pending["records"]) != 1:
        raise ValueError("expected one pending synthetic audit")
    with TemporaryDirectory(dir=".") as directory:
        source, target = Path(directory) / "anchor", Path(directory) / "checkpoint"
        anchor = _anchor(source, scope, pending)
        if anchor != initial["retry"]:
            raise ValueError("anchor mismatch")
        receipt = dict(_receipt(scope, pending["records"][0]), anchorSha256=anchor["digest"])
        args = dict(scope, anchor_digest=anchor["digest"], receipt=receipt)
        apply = FlowStore(source).audit_anchor_receipt
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = apply(target, **args)
        previous = FlowStore(source).audit_org_activation({}, {}, **scope, **_pin(anchor))
        if failure.get("reason") != "write_error" or target.exists() or previous != pending:
            raise ValueError("failed publication changed pending audits")
        retry = apply(target, **args)
        duplicate = apply(target, **args)
        revoked = apply(target, **dict(args, allowed_refs=[]))
        stale = apply(target, **dict(args, receipt=dict(receipt, anchorSha256=prior["retry"]["retry"]["digest"])))
        source.unlink()
        restarted = FlowStore(target).audit_org_checkpoint(**scope, checkpoint_digest=retry["digest"])
        if (retry != duplicate or retry["remaining"] != 0 or restarted != prior["retry"]["restored"]
                or restarted["status"] != "matched" or revoked != {"status": "restricted"}
                or stale != {"status": "unknown"}):
            raise ValueError("checkpoint recovery mismatch")
        return dict(origin="synthetic", scope=scope, anchor=anchor, previous=previous, failure=failure,
                    retry=retry, duplicate=duplicate, restarted=restarted, revoked=revoked, stale=stale)


class AnchorReceiptTest(unittest.TestCase):
    def test_restart(self):
        batch = _batch([4, 19])
        scope = _scope(batch, "c"*64, "branch")
        pending = dict(batch, records=batch["records"][1:])
        with TemporaryDirectory(dir=".") as directory:
            saved = _anchor(Path(directory) / "anchor", scope, pending)
        final = dict(status="matched", records=[], duplicate=[], conflict=[])
        prior = dict(origin="synthetic", scope=scope, initial=dict(restored=pending, retry=saved),
                     retry=dict(restored=final, retry=dict(digest="a"*64)))
        out = anchor_receipt_sample(dict(parallel=dict(pm_ops_audit_org_anchor=prior)))
        self.assertEqual(out["retry"]["received"], 2)
        self.assertEqual(out["restarted"], final)

    def test_scope_and_resume(self):
        batch = _batch([7, 18, 23])
        scope = _scope(batch, "b"*64, "office")
        first, second, third = batch["records"]
        with TemporaryDirectory(dir=".") as directory:
            source, target, final = [Path(directory) / n for n in ("anchor", "next", "final")]
            anchor = _anchor(source, scope, dict(batch, records=[first, third]))
            receipt = dict(_receipt(scope, first), anchorSha256=anchor["digest"])
            args = dict(scope, anchor_digest=anchor["digest"], receipt=receipt)

            def advance(**changes):
                return FlowStore(source).audit_anchor_receipt(target, **dict(args, **changes))

            for change in (dict(organization="east"), dict(partitionSha256="f"*64),
                           dict(anchorSha256="a"*64), dict(record=second), dict(record=None),
                           dict(record=dict(first, atUnix=True)), dict(record=dict(first, atUnix=-1))):
                self.assertEqual(advance(receipt=dict(receipt, **change)), {"status": "unknown"})
            for change in (dict(anchor_digest=None), dict(receipt=None), dict(batch=_batch([7])),
                           dict(partition_digest="d"*64), dict(org="east", allowed_orgs=["east"])):
                self.assertEqual(advance(**change), {"status": "unknown"})
            self.assertEqual(advance(allowed_orgs=[]), {"status": "restricted"})
            self.assertFalse(target.exists())
            saved = advance()
            self.assertEqual(saved["remaining"], 1)
            source.write_bytes(b"broken")
            self.assertEqual(advance(), {"status": "unknown"})
            source.unlink()
            self.assertEqual(advance(), {"status": "unknown"})
            resumed = FlowStore(target).advance_audit_org_checkpoint(
                final, **scope, checkpoint_digest=saved["digest"],
                receipts=[_receipt(scope, first), _receipt(scope, third)])
            self.assertEqual(resumed["remaining"], 0)
