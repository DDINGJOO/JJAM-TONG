from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_cutover import _stage
from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _setup(root, scope, previous, current):
    markers, candidates, saved = {}, {}, []
    for version, pending in enumerate((previous, current), 1):
        path, activation = _stage(scope, root, version, pending)
        candidates[activation["checkpointSha256"]] = path
        marker = root / f"marker-{version}"
        entry = FlowStore(marker).audit_org_cutover(candidates, **scope, activate=activation)
        markers[entry["digest"]] = marker
        saved.append(entry)
    return dict(scope, markers=markers, candidates=candidates), saved


def _pin(saved):
    return dict(sequence=saved["sequence"], digest=saved["digest"])


def activation_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_cutover"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic cutover")
    scope = _scope(prior["restarted"], prior["partitionSha256"], "west")
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        args, saved = _setup(root, scope, prior["previous"], prior["synthetic"])
        if saved != [prior["initial"], prior["retry"]]:
            raise ValueError("unverified cutover")
        first, second = root / "first", root / "second"
        initial = FlowStore(first).audit_org_activation(
            **args, sequence=0, digest=None, append_marker=saved[0]["digest"], destination=first)
        advance = dict(args, **_pin(initial), append_marker=saved[1]["digest"], destination=second)
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = FlowStore(first).audit_org_activation(**advance)
        previous = FlowStore(first).audit_org_activation(**args, **_pin(initial))
        if failure.get("reason") != "write_error" or second.exists() or previous != prior["previous"]:
            raise ValueError("failed write changed confirmed history")
        retry = FlowStore(first).audit_org_activation(**advance)
        latest = dict(args, **_pin(retry))
        replay = FlowStore(first).audit_org_activation(**latest)
        restored = FlowStore(second).audit_org_activation(**latest)
        revoked = FlowStore(second).audit_org_activation(**dict(latest, allowed_orgs=[]))
        if (replay != {"status": "unknown"} or restored != prior["synthetic"]
                or restored["status"] != "matched" or revoked != {"status": "restricted"}):
            raise ValueError("unexpected activation result")
        return dict(origin="synthetic", cutover=prior, initial=initial, failure=failure,
                    previous=previous, retry=retry, replay=replay, synthetic=restored, revoked=revoked)


class ActivationTest(unittest.TestCase):
    def test_retry_and_replay(self):
        batch = _batch([17, 29])
        scope = _scope(batch, "f"*64, "west")
        with TemporaryDirectory(dir=".") as directory:
            args, saved = _setup(Path(directory), scope, batch, dict(records=[]))
            prior = dict(origin="synthetic", restarted=batch, partitionSha256=scope["partition_digest"],
                         initial=saved[0], retry=saved[1], previous=batch,
                         synthetic=dict(status="matched", records=[], duplicate=[], conflict=[]))
            result = activation_sample(dict(parallel=dict(pm_ops_audit_org_cutover=prior)))
            self.assertEqual(result["retry"]["sequence"], 2)
            self.assertEqual(result["synthetic"]["records"], [])

    def test_fork_missing_corrupt_and_scope(self):
        batch = _batch([13, 44, 62])
        scope = _scope(batch, "b"*64, "east")
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            args, saved = _setup(root, scope, batch, dict(records=[]))
            first, fork, latest = root / "first", root / "fork", root / "latest"
            for path, marker in zip((first, fork), saved):
                initial = FlowStore(path).audit_org_activation(
                    **args, sequence=0, digest=None, append_marker=marker["digest"], destination=path)
                if path == first:
                    pin = _pin(initial)
            self.assertEqual(FlowStore(fork).audit_org_activation(**args, **pin), {"status": "unknown"})
            self.assertEqual(FlowStore(fork).audit_org_activation(
                **args, **_pin(initial), append_marker=saved[0]["digest"], destination=latest),
                {"status": "unknown"})
            head = FlowStore(first).audit_org_activation(
                **args, **pin, append_marker=saved[1]["digest"], destination=latest)
            current = dict(args, **_pin(head))
            read = FlowStore(latest).audit_org_activation
            self.assertEqual(read(**current)["records"], [])
            for change in (dict(sequence=1), dict(sequence=True), dict(markers={}),
                           dict(candidates={}), dict(partition_digest="c"*64),
                           dict(org="north", allowed_orgs=["north"]),
                           dict(append_marker=saved[0]["digest"], destination=root / "next")):
                self.assertEqual(read(**dict(current, **change)), {"status": "unknown"})
            self.assertEqual(read(**dict(current, allowed_refs=[])), {"status": "restricted"})
            latest.write_bytes(b"broken")
            self.assertEqual(read(**current), {"status": "unknown"})
            latest.unlink()
            self.assertEqual(read(**current), {"status": "unknown"})
