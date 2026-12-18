from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def org_sample(prior):
    batch = prior["synthetic"]
    rows = batch["records"]
    if (prior["origin"] != "synthetic" or prior["restarted"] != batch or len(rows) < 2
            or prior["saved"]["status"] != "saved" or prior["saved"]["count"] != len(rows)):
        raise ValueError("unexpected merged batch")
    refs = [r["auditRef"] for r in rows]
    assignments = [(ref, "west" if i else "east") for i, ref in enumerate(refs)]
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        original = root / "original"
        pin = FlowStore(original).save_audit_outbox(batch, allowed_refs=refs)
        if pin != prior["saved"]["digest"]:
            raise ValueError("merge digest mismatch")

        def recover(org, **changes):
            args = dict(merged_digest=pin, assignments=assignments, allowed_orgs=[org],
                        allowed_refs=[ref for ref, owner in assignments if owner == org])
            return FlowStore(root / org).audit_org_recovery(org, **dict(args, **changes))

        west = recover("west", merged=batch)
        protected = {p: p.read_bytes() for p in (original, root / "west")}
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = recover("east", merged=batch)
        if failure.get("reason") != "write_error" or (root / "east").exists():
            raise ValueError("expected isolated failure")
        args = dict(digest=west["digest"], audits=rows[1:], received=rows[2:])
        restarted = recover("west", **args)
        east = recover("east", merged=batch)
        delivered = recover("east", digest=east["digest"], audits=rows[:1], received=rows[:1])
        if (restarted != dict(batch, records=rows[1:2]) or delivered.get("status") != "matched"
                or any(p.read_bytes() != raw for p, raw in protected.items())):
            raise ValueError("partition mismatch")
        return dict(origin="synthetic", mergedSha256=pin, west=west, east=east,
                    failure=failure, restarted=restarted, delivered=delivered,
                    synthetic=restarted, restricted=recover("west", allowed_orgs=[], **args),
                    revoked=recover("west", allowed_refs=[], **args),
                    missing=recover("west", assignments=assignments[1:], **args),
                    duplicate=recover("west", assignments=assignments + [(refs[1], "east")], **args),
                    mismatch=recover("west", **dict(args, digest=east["digest"])),
                    unknown=recover("west", **dict(args, received=None)))


class AuditOrgTest(unittest.TestCase):
    def test_partial_delivery_and_recovery(self):
        batch = _batch([3, 71, 9])
        with TemporaryDirectory(dir=".") as directory:
            pin = FlowStore(Path(directory) / "source").save_audit_outbox(
                batch, allowed_refs=[r["auditRef"] for r in batch["records"]])
        prior = dict(origin="synthetic", synthetic=batch, restarted=batch,
                     saved=dict(status="saved", count=3, digest=pin))
        result = org_sample(prior)
        self.assertEqual(result["restarted"]["records"], batch["records"][1:2])
        self.assertEqual(result["east"]["count"], 1)
        self.assertEqual(result["west"]["count"], 2)
        self.assertEqual(result["delivered"]["records"], [])
        for key in ("restricted", "revoked", "duplicate"):
            self.assertEqual(result[key], dict(status="restricted"))
        for key in ("mismatch", "missing", "unknown"):
            self.assertEqual(result[key], dict(status="unknown"))
        prior["saved"]["digest"] = "0" * 64
        with self.assertRaises(ValueError):
            org_sample(prior)

    def test_reassignment_and_file_substitution(self):
        batch = _batch([4, 6])
        rows = batch["records"]
        first, last = (r["auditRef"] for r in rows)
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            pin = FlowStore(root / "batch").save_audit_outbox(batch, allowed_refs=[first, last])
            store = FlowStore(root / "partition")
            args = dict(merged_digest=pin, allowed_orgs=["a", "b"], allowed_refs=[first, last],
                        assignments=[(first, "a"), (last, "b")])
            self.assertEqual(store.audit_org_recovery(
                "a", merged=batch, **dict(args, assignments=[(first, "a")])), dict(status="unknown"))
            self.assertFalse(store.path.exists())
            saved = store.audit_org_recovery("a", merged=batch, **args)
            self.assertNotIn(last.encode(), store.path.read_bytes())
            args.update(digest=saved["digest"], audits=rows, received=[])
            self.assertEqual(store.audit_org_recovery("b", **args), dict(status="unknown"))
            args["assignments"] = [(first, "b"), (last, "a")]
            self.assertEqual(store.audit_org_recovery("b", **args), dict(status="unknown"))
