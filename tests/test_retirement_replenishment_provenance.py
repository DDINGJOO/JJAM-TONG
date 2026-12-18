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
    if evidence is None:
        org = "cedar"
        scopes = [_scope(_batch([25+i, 72+i]), str(i+1)*64, org) for i in range(3)]
    else:
        base = evidence["pm_ops_retirement_portable_backup"]
        prior = evidence["parallel"]["pm_ops_retirement_replenishment_donor"]
        if any(row["origin"] != "synthetic" for row in (base, prior)):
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
        digest = _indexed_pin(org, rows)
        left, right, saved, target = (root / name for name in ("left", "right", "copy", "result"))
        manifest = FlowStore(root / "index")
        if manifest.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != digest:
            raise ValueError("invalid inventory")
        donor = root / "donor"
        for side in (left, right, donor):
            if manifest.backup_retirement_manifest(
                    org, pairs, side, latest_digest=digest, **grants).get("digest") != digest:
                raise ValueError("invalid bundle")
        if evidence is None:
            items = [dict(approvedPosition=i, sourceDigest=_indexed_pin(org, [row]), sourcePosition=1)
                     for i, row in enumerate(rows, 1)]
        else:
            items = prior["restarted"]["items"]
        raw = _receipt(digest, items)
        pin = sha256(raw).hexdigest()
        args = dict(approved_digest=digest, receipt_digest=pin, **grants)
        if evidence is not None and (prior["retry"] != dict(status="repaired", digest=digest, receiptDigest=pin)
                                     or prior["restarted"]["status"] != "verified"):
            raise ValueError("unverified donor")
        if not FlowStore(saved)._publish(raw):
            raise ValueError("missing separate receipt")

        for side in (left, right):
            (side / "manifest").unlink()
            (side / "2.marker").unlink()
        (left / "1.checkpoint").unlink()
        (right / "1.marker").unlink()

        def recover():
            return FlowStore(left).salvage_retirement_replenishment(
                org, right, saved, target, saved_manifest=manifest.path, donor=donor,
                expected_items=items, record_provenance=True, **args)

        def snapshot():
            return {p: p.read_bytes() for p in [*left.iterdir(), *right.iterdir(), *donor.iterdir(),
                                               saved, manifest.path]}

        original = snapshot()
        rename = Path.rename

        def fail_final(path, to):
            if to == target:
                raise OSError("publication failed")
            return rename(path, to)

        with patch.object(Path, "rename", fail_final):
            failed = recover()
        if failed != dict(status="unavailable", reason="write_error") or target.exists() or snapshot() != original:
            raise ValueError("failed publication changed a source")
        retry = recover()
        audit = target / "fragments"
        intact = audit.read_bytes()
        audit_pin = sha256(intact).hexdigest()
        if (retry != dict(status="repaired", digest=digest, receiptDigest=pin, provenanceDigest=audit_pin)
                or snapshot() != original or (target / "sources").read_bytes() != raw
                or FlowStore(target).retirement_source_receipt(org, **args) != dict(status="verified", items=items)):
            raise ValueError("lost original provenance")

        def reopen(tenant=org, provenance=audit_pin, **options):
            return FlowStore(target).retirement_fragment_provenance(
                tenant, provenance_digest=provenance, **{**args, **options})

        expected = []
        for i, row in enumerate(rows, 1):
            for kind in ("checkpoint", "marker"):
                role = {(1, "checkpoint"): "replica", (2, "marker"): "donor"}.get((i, kind), "primary")
                expected.append(dict(position=i, kind=kind, role=role, sha256=row[kind + "_digest"]))
        restarted = reopen()
        if restarted != dict(status="verified", fragments=expected):
            raise ValueError("fragment selection mismatch")

        controls = dict(revoked=reopen(allowed_refs=refs[:-1]), other=reopen("other", allowed_orgs=["other"]),
                        wrong_pin=reopen(provenance="0"*64), wrong_receipt=reopen(receipt_digest="0"*64))
        audit.write_bytes(intact.replace(b'"donor"', b'"primary"'))
        controls["changed"] = reopen()
        audit.write_bytes(intact.replace(b'"marker"', b'"checkpoint"'))
        controls["invalid_kind"] = reopen(provenance=sha256(audit.read_bytes()).hexdigest())
        audit.unlink()
        controls["missing"] = reopen()
        if any(r["status"] not in ("restricted", "unknown") or "fragments" in r for r in controls.values()):
            raise ValueError("disclosed unverified choices")
        return dict(origin="synthetic", actual="unverified", failed=failed, retry=retry,
                    restarted=restarted, controls=controls)


class ProvenanceTest(unittest.TestCase):
    def test_audited_recovery(self):
        report = sample()
        self.assertEqual(["replica", "primary", "primary", "donor", "primary", "primary"],
                         [r["role"] for r in report["restarted"]["fragments"]])
        for key in ("other", "revoked"):
            self.assertEqual(dict(status="restricted"), report["controls"][key])
        for key in ("missing", "invalid_kind", "changed", "wrong_pin"):
            self.assertEqual(dict(status="unknown", reason="unverified_provenance"), report["controls"][key])
