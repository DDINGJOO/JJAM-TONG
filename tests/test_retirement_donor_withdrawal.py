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


def sample(evidence=None, *, all_held=False):
    org = "dock"
    if evidence is None:
        scopes = [_scope(_batch([71+i, 81+i]), str(i+1)*64, org) for i in range(4)]
    else:
        base = evidence["pm_ops_retirement_portable_backup"]
        old = evidence["pm_ops_retirement_source_quarantine"]
        new = evidence["pm_ops_retirement_replacement_receipt"]
        history = evidence["parallel"]["pm_ops_retirement_replacement_history"]
        if any(r["origin"] != "synthetic" for r in (base, old, new, history)):
            raise ValueError("expected synthetic inputs")
        org = base["trusted"][0]["org"]
        scopes = [_scope(e["batch"], e["partition_digest"], org) for e in base["trusted"]]
        scopes.extend(_addition(i, org) for i in range(2))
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
        approval = _indexed_pin(org, rows)
        if evidence is None:
            withdrawn = _indexed_pin(org, rows[::2])
            donor = _indexed_pin(org, rows[::-1])
            other = _indexed_pin(org, rows[1::2])
            before = [dict(approvedPosition=i+1, sourceDigest=withdrawn if i%2 == 0 else other,
                           sourcePosition=i//2+1) for i in range(4)]
            # Position two was supplied by the donor even before substitution.
            for i in ([1, 3] if all_held else [1]):
                before[i].update(sourceDigest=donor, sourcePosition=4-i)
            after = [r if i%2 else dict(r, sourceDigest=donor, sourcePosition=4-i)
                     for i, r in enumerate(before)]
            held = [1, 2, 3, 4] if all_held else [1, 2, 3]
        else:
            withdrawn, donor = old["withdrawn"], new["replacement"]
            before, after = old["items"], new["restarted"]["items"]
            held = [6]
            if (rows[:-2] != base["trusted"] or old["digest"] != approval
                    or new["withdrawn"] != withdrawn or new["restarted"]["status"] != "verified"
                    or new["retry"]["digest"] != approval or new["retry"]["status"] != "replaced"
                    or old["receiptDigest"] != sha256(_receipt(approval, before)).hexdigest()
                    or new["retry"]["receiptDigest"] != sha256(_receipt(approval, after)).hexdigest()):
                raise ValueError("unverified approvals")
        raw = _receipt(approval, after)
        args = dict(approved_digest=approval, withdrawn_digest=withdrawn, donor_digest=donor,
                    before_digest=sha256(_receipt(approval, before)).hexdigest(),
                    after_digest=sha256(raw).hexdigest(), **grants)
        index, source, archive = FlowStore(root / "index"), root / "source", root / "history"
        saved = FlowStore(archive).retirement_replacement_history(
            org, rows, receipts=dict(before=before, after=after), **args)
        if (saved["status"] != "saved"
                or (evidence is not None and history["restarted"] != dict(saved, status="verified"))
                or index.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != approval
                or index.backup_retirement_manifest(org, pairs, source, latest_digest=approval,
                                                    **grants).get("digest") != approval
                or not FlowStore(source / "sources")._publish(raw)):
            raise ValueError("unverified history or backup")

        def run(name="retry", tenant=org, path=archive, **opts):
            return FlowStore(path).retirement_donor_withdrawal(
                tenant, rows, root / name, **{**args, **opts})

        def snapshot():
            return {p: p.read_bytes() for p in [archive, *source.iterdir()]}

        initial = snapshot()
        missing = run("blocked", path=root / "absent", source=source)
        stale = run("blocked", after_digest="b"*64, source=source)
        other = run("blocked", tenant="inland", allowed_orgs=[org, "inland"], source=source)
        revoked = run("blocked", allowed_refs=refs[:-1], source=source)
        publish = FlowStore._publish

        def interrupt(self, data):
            if self.path.name == "withdrawal":
                raise OSError("interrupted")
            return publish(self, data)

        with patch.object(FlowStore, "_publish", interrupt):
            failure = run("failed", source=source)
        retry = run(source=source)
        restarted = run()
        restored = [i for i in range(1, len(rows)+1) if i not in held]
        target = root / "retry"
        if (failure != dict(status="unavailable", reason="write_error") or (root / "failed").exists()
                or snapshot() != initial or (root / "blocked").exists() or missing["status"] != "unknown"
                or stale["status"] != "unknown" or other != revoked or revoked != dict(status="restricted")
                or restarted != retry or run(allowed_refs=refs[:-1]) != revoked
                or retry["status"] != ("partial" if restored else "all_held")
                or retry["held"] != held or retry["restored"] != restored
                or any((target / f"{i}.marker").exists() for i in held)
                or any((target / f"{i}.marker").read_bytes() != (source / f"{i}.marker").read_bytes()
                       for i in restored)):
            raise ValueError("unsafe withdrawal")
        (target / "withdrawal").write_bytes(b"{}")
        tampered = run()
        if tampered["status"] != "unknown":
            raise ValueError("invalid recovery accepted")
        return dict(origin="synthetic", actual="unverified", retry=retry["status"], restarted=restarted,
                    failure=failure, missing=missing, stale=stale, revoked=revoked, other=other, tampered=tampered)


class WithdrawalTest(unittest.TestCase):
    def test_original_positions(self):
        self.assertEqual([4], sample()["restarted"]["restored"])

    def test_no_unaffected_pairs(self):
        self.assertEqual("all_held", sample(all_held=True)["restarted"]["status"])
