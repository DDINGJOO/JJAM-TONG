from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_activation import _pin, _setup, activation_sample
from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _rotate(root, scope, prior):
    outputs = {}
    with TemporaryDirectory(dir=root) as source:
        args, markers = _setup(Path(source), scope, prior["previous"], prior["synthetic"])
        path = Path(source) / "initial"
        pin = dict(sequence=0, digest=None)
        for name, marker, expected in zip(("initial", "retry"), markers, ("previous", "synthetic")):
            new = Path(source) / name
            saved = FlowStore(path).audit_org_activation(
                **args, **pin, append_marker=marker["digest"], destination=new)
            if saved != prior[name]:
                raise ValueError("activation pin mismatch")
            path, pin = new, _pin(saved)
            target = root / name
            with patch.object(FlowStore, "_publish", side_effect=OSError):
                failure = FlowStore(path).audit_org_anchor(target, **args, **pin)
            old = FlowStore(path).audit_org_activation(**args, **pin)
            if failure.get("reason") != "write_error" or target.exists() or old != prior[expected]:
                raise ValueError("failed anchor changed the previous history")
            retry = FlowStore(path).audit_org_anchor(target, **args, **pin)
            if retry.get("status") != "saved" or retry["previousSha256"] != pin["digest"]:
                raise ValueError("anchor retry failed")
            outputs[name] = dict(failure=failure, retry=retry, previous=old)

    # Old activation, marker and checkpoint files are no longer available here.
    for name, item in outputs.items():
        read = FlowStore(root / name).audit_org_activation
        args = dict(scope, markers={}, candidates={}, **_pin(item["retry"]))
        item["restored"] = read(**args)
        item["revoked"] = read(**dict(args, allowed_orgs=[]))
        item["stale"] = read(**dict(args, digest=item["retry"]["previousSha256"]))
        if (item["restored"] != item["previous"] or item["revoked"] != {"status": "restricted"}
                or item["stale"] != {"status": "unknown"}):
            raise ValueError("unexpected anchor recovery")
    return outputs


def anchor_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_activation"]
    cutover = prior["cutover"]
    if activation_sample(dict(parallel=dict(pm_ops_audit_org_cutover=cutover))) != prior:
        raise ValueError("activation evidence mismatch")
    scope = _scope(cutover["restarted"], cutover["partitionSha256"], "west")
    with TemporaryDirectory(dir=".") as directory:
        return dict(origin="synthetic", scope=scope, **_rotate(Path(directory), scope, prior))


class AnchorTest(unittest.TestCase):
    def test_replay_and_continue(self):
        batch = _batch([5, 13, 21])
        scope = _scope(batch, "c"*64, "north")
        pending = dict(batch, records=batch["records"][1:2])
        final = dict(status="matched", records=[], duplicate=[], conflict=[])
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            args, markers = _setup(root, scope, pending, final)
            pin = dict(sequence=0, digest=None)
            path = root / "start"
            prior = dict(previous=pending, synthetic=final)
            for key, marker in zip(("initial", "retry"), markers):
                new = root / ("history-" + key)
                prior[key] = FlowStore(path).audit_org_activation(
                    **args, **pin, append_marker=marker["digest"], destination=new)
                pin, path = _pin(prior[key]), new
            outputs = _rotate(root, scope, prior)
            first, last = (outputs[k]["retry"] for k in ("initial", "retry"))
            self.assertEqual((first["remaining"], last["remaining"]), (1, 0))
            start = FlowStore(root / "initial")
            resumed = start.audit_org_activation(**args, **_pin(first), destination=root / "next",
                                                 append_marker=markers[1]["digest"])
            self.assertEqual(resumed["sequence"], 1)
            self.assertEqual(FlowStore(root / "next").audit_org_activation(**args, **_pin(resumed)), final)
            read = FlowStore(root / "retry").audit_org_activation
            current = dict(args, **_pin(last))
            self.assertEqual(read(**current, destination=root / "regression",
                                  append_marker=markers[0]["digest"]), {"status": "unknown"})
            for change in (dict(org="east", allowed_orgs=["east"]), dict(partition_digest="b"*64),
                           dict(digest=first["digest"]), dict(sequence=False), dict(batch=_batch([5]))):
                self.assertEqual(read(**dict(current, **change)), {"status": "unknown"})
            self.assertEqual(read(**dict(current, allowed_refs=[])), {"status": "restricted"})
            (root / "retry").write_bytes(b"broken")
            self.assertEqual(read(**current), {"status": "unknown"})
            (root / "retry").unlink()
            self.assertEqual(read(**current), {"status": "unknown"})
