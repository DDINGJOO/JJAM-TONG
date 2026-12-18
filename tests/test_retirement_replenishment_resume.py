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
        prior = evidence["pm_ops_retirement_donor_withdrawal"]
        published = evidence["parallel"]["pm_ops_retirement_held_replenishment"]
        if any(r["origin"] != "synthetic" for r in (base, old, new, history, prior, published)):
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
        alternate = bundle("alternate", [rows[i-1] for i in held] + [rows[0], rows[2]])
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
            if base["trusted"] != rows[:-2] or approval != old["digest"]:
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

        expected = list(after)
        for i, pos in enumerate(reversed(held), 1):
            expected[pos-1] = dict(approvedPosition=pos, sourceDigest=supply, sourcePosition=i)
        pin = sha256(_receipt(approval, expected)).hexdigest()
        receipt = dict(status="replenished", digest=approval, positions=held,
                       receiptDigest=pin, supplyDigest=supply)
        if evidence is not None and (published["retry"] != receipt
                or published["restarted"] != dict(status="verified", items=expected)):
            raise ValueError("different replenishment")

        def run(name="retry", verify=True, tenant=org, src="supply", **opts):
            return FlowStore(archive).replenish_retirement_held(
                tenant, rows, partial, root / src, root / name, verify_only=verify,
                **{**args, "supply_digest": supply, **opts})

        initial = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        rename = Path.rename

        def interrupt(path, target):
            if target == root / "before":
                raise OSError("not published")
            result = rename(path, target)
            if target == root / "retry":
                raise OSError("response lost")
            return result

        with patch.object(Path, "rename", interrupt):
            before = run("before", False)
            missing = run("before")
            lost = run(verify=False)
        if (before != dict(status="unavailable", reason="write_error") or lost != before
                or missing != dict(status="unknown", reason="missing_destination")):
            raise ValueError("interruption not observed")
        target = root / "retry"
        with patch.object(FlowStore, "_publish", side_effect=AssertionError("unexpected write")):
            resumed = run()
            stale = run(approved_digest="9"*64)
            different = run(src="alternate", supply_digest=alternate)
            other = run(tenant="island", allowed_orgs=[org, "island"])
            revoked = run(allowed_refs=refs[:-1])
            (target / "sources").rename(root / "held")
            absent = run()
            (root / "held").rename(target / "sources")
            (target / "manifest").write_bytes(b"broken")
            corrupt = run()
        if (resumed != dict(receipt, status="verified") or other != revoked
                or revoked != dict(status="restricted")
                or any(v["status"] not in ("partial", "unknown", "restricted", "unavailable") or "receiptDigest" in v
                       for v in (different, absent, stale, corrupt))
                or any(p.read_bytes() != data for p, data in initial.items())):
            raise ValueError("unsafe resume")
        return dict(origin="synthetic", actual="unverified", before=before, missing=missing,
                    lost=lost, resumed=resumed, stale=stale, different=different, other=other,
                    revoked=revoked, absent=absent, corrupt=corrupt)


class ResumeTest(unittest.TestCase):
    def test_reopen_after_lost_response(self):
        result = sample()
        self.assertEqual([2, 4], result["resumed"]["positions"])
        self.assertEqual("unverified_receipt", result["different"]["reason"])
        self.assertEqual("unverified_receipt", result["absent"]["reason"])
