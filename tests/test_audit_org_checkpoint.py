from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def checkpoint_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_recovery"]
    batch = prior["restarted"]
    rows = batch["records"]
    west, east = prior["west"], prior["east"]
    if (prior["origin"] != "synthetic" or prior["synthetic"] != batch
            or west["status"] != "saved" or west["count"] != len(rows)
            or east["status"] != "saved" or west["digest"] == east["digest"]):
        raise ValueError("unexpected synthetic partition")
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        args = dict(org="west", partition_digest=west["digest"], batch=batch,
                    allowed_orgs=["west"], allowed_refs=[r["auditRef"] for r in rows])

        def call(name, **changes):
            return FlowStore(root / name).audit_org_checkpoint(**dict(args, **changes))

        saved = call("first", received=[])
        replay = dict(checkpoint_digest=saved["digest"])
        restarted = call("first", **replay)
        original = (root / "first").read_bytes()
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = call("next", received=rows)
        if (failure.get("reason") != "write_error" or (root / "next").exists()
                or restarted != batch or call("first", **replay) != batch):
            raise ValueError("failed checkpoint changed prior recovery")
        retry = call("next", received=rows)
        completed = call("next", checkpoint_digest=retry["digest"])
        if completed.get("status") != "matched" or (root / "first").read_bytes() != original:
            raise ValueError("failed receipt replay")
        return dict(origin="synthetic", partitionSha256=west["digest"], saved=saved,
                    restarted=restarted, failure=failure, retry=retry, synthetic=completed,
                    missing=call("missing"), revoked=call("first", allowed_refs=[], **replay),
                    other=call("first", partition_digest=east["digest"], **replay),
                    generation=call("next", **replay))


class AuditOrgCheckpointTest(unittest.TestCase):
    def test_partial_restart_and_write_failure(self):
        batch = _batch([2, 4, 9])
        rows = batch["records"]
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            args = dict(org="north", partition_digest="a"*64, batch=batch,
                        allowed_orgs=["north", "south"], allowed_refs=[r["auditRef"] for r in rows])

            def call(name, **changes):
                return FlowStore(root / name).audit_org_checkpoint(**dict(args, **changes))

            south = dict(org="south", partition_digest="b"*64, batch=_batch([8]))
            south["allowed_refs"] = [south["batch"]["records"][0]["auditRef"]]
            other = call("other", received=[], **south)
            first = call("first", received=rows[1:2])
            self.assertEqual((1, 2), (first["received"], first["remaining"]))
            replay = dict(checkpoint_digest=first["digest"])
            pending = dict(batch, records=[rows[0], rows[2]])
            self.assertEqual(call("first", **replay), pending)
            before = {p: p.read_bytes() for p in root.iterdir()}
            with patch.object(FlowStore, "_publish", side_effect=OSError):
                self.assertEqual(call("next", received=rows)["reason"], "write_error")
            final = call("next", received=rows)
            self.assertEqual(call("next", checkpoint_digest=final["digest"])["status"], "matched")
            for path, raw in before.items():
                self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(call("other", checkpoint_digest=other["digest"], **south), south["batch"])
            for changes in (dict(org="south"), dict(partition_digest="c"*64),
                            dict(batch=_batch([2, 4])), dict(received=[])):
                self.assertEqual(call("first", **changes, **replay), dict(status="unknown"))
            for changes in (dict(allowed_orgs=[]), dict(allowed_refs=args["allowed_refs"][:1])):
                self.assertEqual(call("first", **changes, **replay), dict(status="restricted"))
            for receipts in (None, [rows[0]]*2, [dict(rows[0], atUnix=-1)], south["batch"]["records"]):
                self.assertEqual(call("bad", received=receipts), dict(status="unknown"))
            self.assertFalse((root / "bad").exists())

    def test_saved_partition(self):
        batch = _batch([1])
        prior = dict(origin="synthetic", restarted=batch, synthetic=batch,
                     west=dict(status="saved", count=1, digest="1"*64),
                     east=dict(status="saved", count=1, digest="2"*64))
        result = checkpoint_sample(dict(parallel=dict(pm_ops_audit_org_recovery=prior)))
        self.assertEqual(result["synthetic"]["records"], [])
        self.assertEqual(result["revoked"], dict(status="restricted"))
        for key in ("missing", "other", "generation"):
            self.assertEqual(result[key], dict(status="unknown"))
