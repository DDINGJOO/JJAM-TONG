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
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _addition(i, org):
    # Reproduce the two synthetic additions from backup_refresh and delta_chain.
    batch, partition = [([770051, 770052], "e"), ([86571, 86572], "d")][i]
    return _scope(_batch(batch), partition * 64, org)


def source_quarantine_sample(evidence):
    base = evidence["pm_ops_retirement_portable_backup"]
    prior = evidence["parallel"]["pm_ops_retirement_source_receipt"]
    initial = base["trusted"]
    org = initial[0]["org"]
    if (base["origin"] != "synthetic" or prior["origin"] != "synthetic"
            or prior["restarted"]["status"] != "verified" or base["digest"] != _indexed_pin(org, initial)):
        raise ValueError("expected previous synthetic approval")
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        rows, pairs = [], {}
        scopes = [_scope(e["batch"], e["partition_digest"], org) for e in initial]
        for i, scope in enumerate(scopes + [_addition(0, org), _addition(1, org)]):
            part = root / str(i)
            part.mkdir()
            row = _entry(scope, *_prepare(part, scope))
            rows.append(row)
            pairs[row["marker_digest"]] = part / "backup", part / "replica"
        groups = [initial, [rows[-2], rows[0]], [rows[0], rows[-1], rows[-2]]]
        pins = [_indexed_pin(org, g) for g in groups]
        approval = _indexed_pin(org, rows)
        items = prior["restarted"]["items"]
        raw = json.dumps(dict(approvedDigest=approval, items=items), sort_keys=True, separators=(",", ":")).encode()
        pin = prior["retry"]["receiptDigest"]
        if (rows[:-2] != initial or prior["digest"] != approval or prior["retry"]["digest"] != approval
                or pins != prior["sourceDigests"] or sha256(raw).hexdigest() != pin):
            raise ValueError("unverified receipt")
        refs = [r["auditRef"] for row in rows for r in row["batch"]["records"]]
        grants = dict(allowed_orgs=[org], allowed_refs=refs)
        bundle, index = root / "bundle", FlowStore(root / "index")
        if (index.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != approval
                or index.backup_retirement_manifest(org, pairs, bundle, latest_digest=approval,
                                                    **grants).get("digest") != approval
                or not FlowStore(bundle / "sources")._publish(raw)):
            raise ValueError("could not rebuild synthetic bundle")
        target, failed = root / "review", root / "failed"

        def review(path=target, tenant=org, **options):
            args = dict(source_digest=pins[2], approved_digest=approval, receipt_digest=pin, **grants)
            return FlowStore(bundle).retirement_source_quarantine(tenant, path, **{**args, **options})

        before = {p: p.read_bytes() for p in bundle.iterdir()}
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = review(failed, save=True)
        retry, restarted = review(save=True), review()
        unused = review(root / "unused", source_digest=_indexed_pin(org, [rows[0]]), save=True)
        revoked = review(allowed_refs=refs[:-1])
        other = review(tenant="elsewhere", allowed_orgs=[org, "elsewhere"])
        if (failure != dict(status="unavailable", reason="write_error") or failed.exists()
                or retry != dict(status="review_required", positions=[len(rows)]) or restarted != retry
                or unused != dict(status="unused", positions=[]) or revoked != dict(status="restricted")
                or other != revoked or review(save=True).get("reason") != "occupied"
                or review(source_digest=pins[1])["status"] != "unknown"
                or review(receipt_digest=approval)["status"] != "unknown"
                or before != {p: p.read_bytes() for p in bundle.iterdir()}):
            raise ValueError("unsafe withdrawal decision")
        target.write_bytes(b"{}")
        tampered = review()
        target.unlink()
        missing = review()
        if missing != dict(status="unknown", reason="unverified_quarantine") or missing != tampered:
            raise ValueError("unverified withdrawal")
        return dict(origin="synthetic", actual="unverified", digest=approval, receiptDigest=pin,
                    sourceDigests=pins, items=items, withdrawn=pins[2], failure=failure, retry=retry,
                    restarted=restarted, unused=unused, revoked=revoked, other=other,
                    tampered=tampered, missing=missing)


class QuarantineTest(unittest.TestCase):
    def test_overlapping_donors(self):
        org = "quay"
        scopes = [_scope(_batch([11+i, 51+i]), str(i+1)*64, org) for i in range(3)]
        rows = []
        for scope in scopes + [_addition(0, org), _addition(1, org)]:
            with TemporaryDirectory(dir=".") as folder:
                rows.append(_entry(scope, *_prepare(Path(folder), scope)))
        groups = [rows[:3], [rows[3], rows[0]], [rows[0], rows[4], rows[3]]]
        pins = [_indexed_pin(org, group) for group in groups]
        items = [dict(approvedPosition=i, sourceDigest=pins[k], sourcePosition=j)
                 for i, (k, j) in enumerate([(0, 1), (0, 2), (0, 3), (1, 1), (2, 2)], 1)]
        approval = _indexed_pin(org, rows)
        raw = json.dumps(dict(approvedDigest=approval, items=items), sort_keys=True, separators=(",", ":")).encode()
        prior = dict(origin="synthetic", digest=approval, sourceDigests=pins,
                     retry=dict(receiptDigest=sha256(raw).hexdigest(), digest=approval),
                     restarted=dict(status="verified", items=items))
        evidence = dict(pm_ops_retirement_portable_backup=dict(origin="synthetic", digest=pins[0], trusted=rows[:3]),
                        parallel=dict(pm_ops_retirement_source_receipt=prior))
        self.assertEqual(source_quarantine_sample(evidence)["restarted"]["positions"], [5])
        items[0]["sourceDigest"] = pins[2]
        with self.assertRaises(ValueError):
            source_quarantine_sample(evidence)
