from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _stage(scope, directory, version, pending):
    path = Path(directory) / str(version)
    received = [r for r in scope["batch"]["records"] if r not in pending["records"]]
    saved = FlowStore(path).audit_org_checkpoint(**scope, received=received, version=version)
    return path, dict(version=version, checkpointSha256=saved["digest"])


def cutover_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_upgrade"]
    if prior["origin"] != "synthetic" or prior["synthetic"] != prior["reopened"]:
        raise ValueError("expected verified synthetic upgrade")
    scope = _scope(prior["restarted"], prior["partitionSha256"], "west")
    with TemporaryDirectory(dir=".") as directory:
        first, second = Path(directory) / "initial", Path(directory) / "next"
        source, old = _stage(scope, directory, 1, prior["before"])
        choices = {old["checkpointSha256"]: source}
        initial = FlowStore(first).audit_org_cutover(choices, **scope, activate=old)
        target, new = _stage(scope, directory, 2, prior["reopened"])
        if new["checkpointSha256"] != prior["advanced"]["digest"]:
            raise ValueError("candidate differs from prior checkpoint")
        choices[new["checkpointSha256"]] = target
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = FlowStore(second).audit_org_cutover(choices, **scope, activate=new)
        previous = FlowStore(first).audit_org_cutover(choices, **scope, marker_digest=initial["digest"])
        if failure.get("reason") != "write_error" or second.exists() or previous != prior["before"]:
            raise ValueError("failed cutover changed the active checkpoint")
        retry = FlowStore(second).audit_org_cutover(choices, **scope, activate=new)
        args = dict(scope, marker_digest=retry["digest"])
        reopened = FlowStore(second).audit_org_cutover(choices, **args)
        revoked = FlowStore(second).audit_org_cutover(choices, **dict(args, allowed_refs=[]))
        if reopened != prior["reopened"] or revoked != {"status": "restricted"}:
            raise ValueError("unexpected restored progress or authorization")
        return dict(origin="synthetic", restarted=prior["restarted"], partitionSha256=prior["partitionSha256"],
                    initial=initial, failure=failure, previous=previous, retry=retry,
                    synthetic=reopened, revoked=revoked)


class CutoverTest(unittest.TestCase):
    def test_failed_publication_and_retry(self):
        for numbers in ([11, 23, 45], [17, 31]):
            batch = _batch(numbers)
            scope = _scope(batch, "b"*64, "west")
            with TemporaryDirectory(dir=".") as directory:
                prior = dict(origin="synthetic", restarted=batch, partitionSha256=scope["partition_digest"])
                for version, key in [(1, "before"), (2, "reopened")]:
                    store = FlowStore(Path(directory) / str(version))
                    saved = store.audit_org_checkpoint(**scope, version=version, received=batch["records"][:version])
                    prior[key] = store.audit_org_checkpoint(**scope, version=version, checkpoint_digest=saved["digest"])
                prior.update(advanced=saved, synthetic=prior["reopened"])
                result = cutover_sample(dict(parallel=dict(pm_ops_audit_org_upgrade=prior)))
                self.assertEqual(result["previous"]["records"], batch["records"][1:])
                self.assertEqual(result["synthetic"]["records"], batch["records"][2:])
                self.assertEqual(result["retry"]["version"], 2)

    def test_no_fallback(self):
        batch = _batch([53, 71, 85])
        scope = _scope(batch, "d"*64, "north")
        with TemporaryDirectory(dir=".") as directory:
            marker = Path(directory) / "marker"
            source, old = _stage(scope, directory, 1, batch)
            target, new = _stage(scope, directory, 2, dict(records=batch["records"][1:]))
            choices = {old["checkpointSha256"]: source, new["checkpointSha256"]: target}
            select = FlowStore(marker).audit_org_cutover
            self.assertEqual(select(choices, **scope, activate=dict(new, version=1))["status"], "unknown")
            saved = select(choices, **scope, activate=new)
            args = dict(scope, marker_digest=saved["digest"])
            for change in (dict(partition_digest="a"*64), dict(org="south", allowed_orgs=["south"]),
                           dict(marker_digest="0"*64), dict(batch=_batch([53, 71]))):
                self.assertEqual(select(choices, **dict(args, **change))["status"], "unknown")
            self.assertEqual(select(choices, **dict(args, allowed_orgs=[])), {"status": "restricted"})
            self.assertEqual(select({old["checkpointSha256"]: source}, **args)["status"], "unknown")
            original = target.read_bytes()
            target.write_bytes(b"broken")
            self.assertEqual(select(choices, **args)["status"], "unknown")
            target.write_bytes(original)
            marker.write_bytes(b"broken")
            self.assertEqual(select(choices, **args)["status"], "unknown")
