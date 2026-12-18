from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from tests.test_retirement_manifest_downgrade import _indexed_pin
from tests.test_retirement_source_quarantine import _addition
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _receipt(pin, items):
    return json.dumps(dict(approvedDigest=pin, items=items), sort_keys=True, separators=(",", ":")).encode()


def sample(evidence=None):
    org = "pier"
    if evidence is None:
        scopes = [_scope(_batch([12+i, 31+i]), str(i+1)*64, org) for i in range(3)]
    else:
        base = evidence["pm_ops_retirement_portable_backup"]
        prior = evidence["parallel"]["pm_ops_retirement_source_quarantine"]
        org = base["trusted"][0]["org"]
        if base["origin"] != "synthetic" or prior["origin"] != "synthetic":
            raise ValueError("expected synthetic data")
        scopes = [_scope(e["batch"], e["partition_digest"], org) for e in base["trusted"]]
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        rows, pairs = [], {}
        for i, scope in enumerate(scopes + [_addition(0, org), _addition(1, org)]):
            part = root / str(i)
            part.mkdir()
            row = _entry(scope, *_prepare(part, scope))
            rows.append(row)
            pairs[row["marker_digest"]] = part / "backup", part / "replica"
        refs = [r["auditRef"] for row in rows for r in row["batch"]["records"]]
        grants = dict(allowed_orgs=[org], allowed_refs=refs)

        def bundle(name, group):
            pin = _indexed_pin(org, group)
            chosen = {e["marker_digest"]: pairs[e["marker_digest"]] for e in group}
            index = FlowStore(root / (name + ".index"))
            if (index.save_retirement_manifest(org, group, indexed=True, **grants).get("digest") != pin
                    or index.backup_retirement_manifest(org, chosen, root / name, latest_digest=pin,
                                                        **grants).get("digest") != pin):
                raise ValueError("invalid fixture")
            return pin

        original, supply, review = root / "original", root / "supply", root / "review"
        approval = bundle("original", rows)
        replacement = bundle("supply", [rows[-1], rows[0]])
        short = bundle("short", [rows[0]])
        withdrawn = bundle("withdrawn", [rows[0], rows[-1], rows[-2]])
        n = len(rows)
        if evidence is None:
            items = [dict(approvedPosition=i, sourcePosition=i, sourceDigest=_indexed_pin(org, rows[:-2]))
                     for i in range(1, n-1)]
            items += [dict(approvedPosition=n-1, sourcePosition=3, sourceDigest=withdrawn),
                      dict(approvedPosition=n, sourcePosition=2, sourceDigest=withdrawn)]
            replacement = bundle("both", [rows[-1], rows[-2]])
            supply = root / "both"
            positions = [n-1, n]
        else:
            items, positions = prior["items"], [n]
            if (rows[:-2] != base["trusted"] or base["digest"] != _indexed_pin(org, rows[:-2])
                    or prior["digest"] != approval or prior["withdrawn"] != withdrawn
                    or prior["restarted"] != dict(status="review_required", positions=positions)):
                raise ValueError("prior approval mismatch")
        raw = _receipt(approval, items)
        pin = sha256(raw).hexdigest()
        if (evidence is not None and pin != prior["receiptDigest"]) or not FlowStore(original / "sources")._publish(raw):
            raise ValueError("receipt mismatch")
        args = dict(approved_digest=approval, receipt_digest=pin, source_digest=withdrawn, **grants)
        store = FlowStore(original)
        if store.retirement_source_quarantine(org, review, save=True, **args) != dict(
                status="review_required", positions=positions):
            raise ValueError("unexpected quarantine")
        target = root / "target"

        def replace(path=target, tenant=org, donor=supply, **options):
            opts = dict(args, donor_digest=replacement)
            return store.replace_retirement_source(tenant, review, donor, path, **{**opts, **options})

        def snapshot():
            return {p: p.read_bytes() for d in [original, supply] for p in d.iterdir()}

        before = snapshot()
        missing = replace(donor=root / "short", donor_digest=short)
        reused = replace(donor=root / "withdrawn", donor_digest=withdrawn)
        revoked = replace(allowed_refs=refs[:-1])
        other = replace(tenant="elsewhere", allowed_orgs=[org, "elsewhere"])
        file = supply / "1.checkpoint"
        saved = file.read_bytes()
        file.write_bytes(b"{}")
        mismatch = replace()
        file.write_bytes(saved)
        publish = FlowStore._publish

        def interrupt(self, data):
            if self.path.name == "sources":
                raise OSError("receipt interrupted")
            return publish(self, data)

        with patch.object(FlowStore, "_publish", interrupt):
            failure = replace(root / "failed")
        if (failure != dict(status="unavailable", reason="write_error") or (root / "failed").exists()
                or target.exists() or before != snapshot() or missing.get("reason") != "missing_replacement"
                or reused.get("reason") != "non_independent_source" or revoked != dict(status="restricted")
                or other != revoked or set(mismatch) != {"status"} or mismatch["status"] == "replaced"):
            raise ValueError("unsafe replacement")
        retry = replace()
        expected = list(items)
        for i in positions:
            expected[i-1] = dict(approvedPosition=i, sourcePosition=n-i+1, sourceDigest=replacement)
        new_pin = sha256(_receipt(approval, expected)).hexdigest()
        reopened = FlowStore(target).retirement_source_receipt(
            org, approved_digest=approval, receipt_digest=new_pin, **grants)
        if (retry != dict(status="replaced", positions=positions, digest=approval, receiptDigest=new_pin)
                or reopened != dict(status="verified", items=expected) or before != snapshot()
                or replace().get("reason") != "occupied"):
            raise ValueError("replacement not verified")
        return dict(origin="synthetic", actual="unverified", withdrawn=withdrawn, replacement=replacement,
                    retry=retry, restarted=reopened, missing=missing, reused=reused, revoked=revoked,
                    other=other, mismatch=mismatch, failure=failure)


class ReplacementTest(unittest.TestCase):
    def test_noncontiguous_source_order(self):
        result = sample()
        self.assertEqual([4, 5], result["retry"]["positions"])
        self.assertEqual([1, 2, 3, 2, 1], [i["sourcePosition"] for i in result["restarted"]["items"]])
        self.assertEqual({"status": "restricted"}, result["revoked"])
