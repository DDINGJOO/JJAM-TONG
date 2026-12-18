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
    rows, org = [], "harbor"
    if evidence is not None:
        base = evidence["pm_ops_retirement_portable_backup"]
        old = evidence["pm_ops_retirement_source_quarantine"]
        new = evidence["parallel"]["pm_ops_retirement_replacement_receipt"]
        if any(e["origin"] != "synthetic" for e in (base, old, new)):
            raise ValueError("expected synthetic evidence")
        rows = list(base["trusted"])
        org = rows[0]["org"]
        additions = [_addition(i, org) for i in range(2)]
    else:
        additions = [_scope(_batch([41+i, 51+i]), str(i+1)*64, org) for i in range(4)]
    # Only the independently retained inventory survives this scope.
    with TemporaryDirectory(dir=".") as folder:
        for i, scope in enumerate(additions):
            part = Path(folder) / str(i)
            part.mkdir()
            rows.append(_entry(scope, *_prepare(part, scope)))
    approval = _indexed_pin(org, rows)

    def digest(items):
        return sha256(_receipt(approval, items)).hexdigest()

    if evidence is None:
        withdrawn = _indexed_pin(org, [rows[0], rows[2]])
        donor = _indexed_pin(org, [rows[2], rows[0]])
        other = _indexed_pin(org, [rows[1], rows[3]])
        before = [dict(approvedPosition=i+1, sourceDigest=other if i % 2 else withdrawn,
                       sourcePosition=i//2+1) for i in range(4)]
        after = [r if i % 2 else dict(r, sourceDigest=donor, sourcePosition=2-i//2)
                 for i, r in enumerate(before)]
        positions = [1, 3]
    else:
        withdrawn, donor = old["withdrawn"], new["replacement"]
        before, after = old["items"], new["restarted"]["items"]
        positions = old["restarted"]["positions"]
        if (old["digest"] != approval or old["receiptDigest"] != digest(before)
                or old["restarted"]["status"] != "review_required" or new["withdrawn"] != withdrawn
                or new["restarted"]["status"] != "verified" or new["retry"] != dict(
                    status="replaced", digest=approval, receiptDigest=digest(after), positions=positions)):
            raise ValueError("unverified prior receipts")
    refs = [r["auditRef"] for row in rows for r in row["batch"]["records"]]
    args = dict(approved_digest=approval, withdrawn_digest=withdrawn, donor_digest=donor,
                before_digest=digest(before), after_digest=digest(after), allowed_orgs=[org], allowed_refs=refs)
    receipts = dict(before=before, after=after)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        source = root / "retained"
        original = _receipt(approval, before)
        source.write_bytes(original)

        def history(name="archive", tenant=org, **opts):
            return FlowStore(root / name).retirement_replacement_history(tenant, rows, **{**args, **opts})

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = history("failed", receipts=receipts)
        missing = history()
        changed = list(after)
        i = next(i for i, r in enumerate(before) if r["sourceDigest"] != withdrawn)
        changed[i] = dict(changed[i], sourceDigest="f"*64)
        extra = history("extra", receipts=dict(receipts, after=changed), after_digest=digest(changed))
        retry = history(receipts=receipts)
        restarted = history()
        revoked = history(allowed_refs=refs[:-1])
        other = history(tenant="inland", allowed_orgs=[org, "inland"])
        stale = history(before_digest="c"*64)
        occupied = history(receipts=receipts)
        archive = root / "archive"
        archive.write_bytes(archive.read_bytes().replace(b"source_withdrawn", b"unauthorized"))
        tampered = history()
        unknown = dict(status="unknown", reason="unverified_history")
        if (failure != dict(status="unavailable", reason="write_error") or (root / "failed").exists()
                or source.read_bytes() != original or (root / "extra").exists()
                or retry["status"] != "saved" or restarted != dict(retry, status="verified")
                or [c["approvedPosition"] for c in restarted["changes"]] != positions
                or revoked != dict(status="restricted") or other != revoked
                or occupied.get("reason") != "occupied" or any(r != unknown for r in (extra, missing, stale, tampered))):
            raise ValueError("unsafe history")
        return dict(origin="synthetic", actual="unverified", failure=failure, retry=retry["status"],
                    restarted=restarted, missing=missing, extra=extra, revoked=revoked, other=other,
                    stale=stale, tampered=tampered)


class HistoryTest(unittest.TestCase):
    def test_nonadjacent_reordered_replacements(self):
        result = sample()
        self.assertEqual([dict(approvedPosition=1, previousPosition=1, replacementPosition=2),
                          dict(approvedPosition=3, previousPosition=2, replacementPosition=1)],
                         result["restarted"]["changes"])
        self.assertEqual("source_withdrawn", result["restarted"]["reason"])
        self.assertNotEqual(result["restarted"]["withdrawnDigest"], result["restarted"]["donorDigest"])
