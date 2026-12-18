from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from tests.test_retirement_manifest_downgrade import _indexed_pin
from tests.test_retirement_replacement_receipt import _receipt
from tests.test_retirement_source_quarantine import _addition
from jjamtong.tools.evidence_web.flow_store import FlowStore


def sample(evidence=None):
    org = "harbor"
    if evidence is None:
        scopes = [_scope(_batch([21+i, 41+i]), str(i+1)*64, org) for i in range(4)]
        held = [2, 4]
    else:
        base = evidence["pm_ops_retirement_portable_backup"]
        old = evidence["pm_ops_retirement_source_quarantine"]
        new = evidence["pm_ops_retirement_replacement_receipt"]
        history = evidence["pm_ops_retirement_replacement_history"]
        prior = evidence["parallel"]["pm_ops_retirement_donor_withdrawal"]
        if any(r["origin"] != "synthetic" for r in (base, old, new, history, prior)):
            raise ValueError("expected synthetic inputs")
        org = base["trusted"][0]["org"]
        scopes = [_scope(e["batch"], e["partition_digest"], org) for e in base["trusted"]]
        scopes.extend(_addition(i, org) for i in range(2))
        held = [6]
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        rows, pairs = [], {}
        for i, scope in enumerate(scopes):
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

        approval = bundle("original", rows)
        supply = bundle("supply", [rows[i-1] for i in reversed(held)])
        short = bundle("short", rows[:1])
        if evidence is None:
            withdrawn = _indexed_pin(org, rows[1::2])
            donor = _indexed_pin(org, rows[1::2] + rows[:1])
            other = _indexed_pin(org, rows[::2])
            before = [dict(approvedPosition=i, sourcePosition=(i+1)//2,
                           sourceDigest=withdrawn if i in held else other) for i in range(1, 5)]
            after = [dict(r, sourceDigest=donor) if r["approvedPosition"] in held else r for r in before]
        else:
            withdrawn, donor = old["withdrawn"], new["replacement"]
            before, after = old["items"], new["restarted"]["items"]
            if (base["trusted"] != rows[:-2] or approval != old["digest"]
                    or old["receiptDigest"] != sha256(_receipt(approval, before)).hexdigest()
                    or new["retry"]["receiptDigest"] != sha256(_receipt(approval, after)).hexdigest()):
                raise ValueError("invalid receipts")
        raw = _receipt(approval, after)
        args = dict(approved_digest=approval, withdrawn_digest=withdrawn, donor_digest=donor,
                    before_digest=sha256(_receipt(approval, before)).hexdigest(),
                    after_digest=sha256(raw).hexdigest(), **grants)
        archive, partial, original = root / "history", root / "partial", root / "original"
        saved = FlowStore(archive).retirement_replacement_history(
            org, rows, receipts=dict(before=before, after=after), **args)
        if not FlowStore(original / "sources")._publish(raw):
            raise ValueError("missing receipt")
        recovery = FlowStore(archive).retirement_donor_withdrawal(org, rows, partial, source=original, **args)
        if (saved["status"] != "saved" or recovery.get("held") != held or
                evidence is not None and (dict(saved, status="verified") != history["restarted"]
                                          or recovery != prior["restarted"])):
            raise ValueError("invalid recovery")

        def run(name="blocked", tenant=org, source="supply", supply_digest=supply, **opts):
            return FlowStore(archive).replenish_retirement_held(
                tenant, rows, partial, root / source, root / name, supply_digest=supply_digest,
                **{**args, **opts})

        def snapshot():
            return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

        initial = snapshot()
        missing = run(source="short", supply_digest=short)
        reused = run(supply_digest=donor)
        stale = run(approved_digest="9"*64)
        other = run(tenant="island", allowed_orgs=[org, "island"])
        revoked = run(allowed_refs=refs[:-1])
        publish = FlowStore._publish

        def interrupt(self, data):
            if self.path.name == "sources":
                raise OSError("interrupted")
            return publish(self, data)

        with patch.object(FlowStore, "_publish", interrupt):
            failure = run("failed")
        if (failure != dict(status="unavailable", reason="write_error") or (root / "failed").exists()
                or snapshot() != initial or (root / "blocked").exists() or missing["status"] != "partial"
                or reused.get("reason") != "non_independent_source" or stale["status"] != "unknown"
                or run(supply_digest=withdrawn) != reused or run(supply_digest=short)["status"] != "unknown"
                or other != revoked or revoked != dict(status="restricted")):
            raise ValueError("unsafe recovery")
        result = run("retry")
        expected = list(after)
        for i, pos in enumerate(reversed(held), 1):
            expected[pos-1] = dict(approvedPosition=pos, sourceDigest=supply, sourcePosition=i)
        pin = sha256(_receipt(approval, expected)).hexdigest()
        restarted = FlowStore(root / "retry").retirement_source_receipt(
            org, approved_digest=approval, receipt_digest=pin, **grants)
        if (result != dict(status="replenished", digest=approval, positions=held,
                           receiptDigest=pin, supplyDigest=supply)
                or restarted != dict(status="verified", items=expected)
                or any(p.read_bytes() != raw for p, raw in initial.items())
                or any((root / "retry" / p.name).read_bytes() != p.read_bytes()
                       for p in partial.iterdir() if p.name != "withdrawal")):
            raise ValueError("unexpected replenishment")
        return dict(origin="synthetic", actual="unverified", retry=result, restarted=restarted,
                    failure=failure, missing=missing, reused=reused, stale=stale, other=other, revoked=revoked)


class ReplenishmentTest(unittest.TestCase):
    def test_noncontiguous_positions(self):
        result = sample()
        self.assertEqual([2, 4], result["retry"]["positions"])
        self.assertEqual([2, 1], [r["sourcePosition"] for r in result["restarted"]["items"][1::2]])
