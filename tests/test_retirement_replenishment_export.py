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
        org = "upland"
        scopes = [_scope(_batch([16+i, 53+i]), str(i+1)*64, org) for i in range(2)]
    else:
        base = evidence["pm_ops_retirement_portable_backup"]
        prior = evidence["parallel"]["pm_ops_retirement_replenishment_repair"]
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
        source, saved = root / "bundle", root / "separate"
        manifest = FlowStore(root / "index")
        if (manifest.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != digest
                or manifest.backup_retirement_manifest(org, pairs, source, latest_digest=digest,
                                                        **grants).get("digest") != digest):
            raise ValueError("invalid bundle")
        if evidence is None:
            items = [dict(approvedPosition=i, sourceDigest=_indexed_pin(org, [row]), sourcePosition=1)
                     for i, row in enumerate(rows, 1)]
        else:
            items = prior["restarted"]["items"]
        raw = _receipt(digest, items)
        pin = sha256(raw).hexdigest()
        if evidence is not None and (prior["retry"] != dict(status="repaired", digest=digest,
                                                           receiptDigest=pin)
                                     or prior["restarted"]["status"] != "verified"):
            raise ValueError("unverified prior receipt")
        args = dict(approved_digest=digest, receipt_digest=pin, **grants)

        def export(target=saved, tenant=org, **options):
            return FlowStore(source).export_retirement_replenishment(
                tenant, target, **{**args, "expected_items": items, **options})

        receipt = source / "sources"
        controls = dict(missing=export())
        if not FlowStore(receipt)._publish(raw):
            raise ValueError("unexpected source")
        controls.update(nested=export(source / "nested"), revoked=export(allowed_refs=refs[:-1]),
                        other=export(tenant="elsewhere", allowed_orgs=[org, "elsewhere"]),
                        mismatch=export(expected_items=[dict(items[0], sourceDigest="0"*64)] + items[1:]),
                        stale=export(approved_digest="f"*64))
        receipt.write_bytes(b"invalid")
        controls["damaged"] = export()
        receipt.write_bytes(raw)
        if (saved.exists() or (source / "nested").exists()
                or any("receiptDigest" in r or r["status"] == "exported" for r in controls.values())):
            raise ValueError("invalid publication")
        original = {p: p.read_bytes() for p in source.iterdir()}
        with patch("jjamtong.tools.evidence_web.flow_store.os.link", side_effect=OSError("publication failed")):
            failed = export()
        if (failed != dict(status="unavailable", reason="write_error") or saved.exists()
                or {p: p.read_bytes() for p in source.iterdir()} != original):
            raise ValueError("failed export changed the bundle")
        retry = export()
        controls["occupied"] = export()
        if (retry != dict(status="exported", digest=digest, receiptDigest=pin)
                or controls["occupied"].get("reason") != "occupied"
                or saved.samefile(receipt) or FlowStore(saved)._private_bytes() != raw
                or {p: p.read_bytes() for p in source.iterdir()} != original):
            raise ValueError("archive mismatch")
        receipt.unlink()
        repaired = FlowStore(source).repair_retirement_replenishment(
            org, saved, root / "restored", expected_items=items, **args)
        restarted = FlowStore(root / "restored").retirement_source_receipt(org, **args)
        if (repaired != dict(retry, status="repaired") or restarted != dict(status="verified", items=items)
                or saved.read_bytes() != raw):
            raise ValueError("recovery mismatch")
        return dict(origin="synthetic", actual="unverified", physicalIndependence="unknown",
                    failed=failed, controls=controls, retry=retry, repaired=repaired, restarted=restarted)


class ExportTest(unittest.TestCase):
    def test_archive_and_restore(self):
        report = sample()
        self.assertEqual([1, 2], [row["approvedPosition"] for row in report["restarted"]["items"]])
        for key in ("other", "revoked"):
            self.assertEqual({"status": "restricted"}, report["controls"][key])
        for key in ("missing", "damaged", "mismatch"):
            self.assertEqual("unverified_receipt", report["controls"][key]["reason"])
        self.assertEqual("inside_source", report["controls"]["nested"]["reason"])
