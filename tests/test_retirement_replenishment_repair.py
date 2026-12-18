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
        org = "ridge"
        scopes = [_scope(_batch([12+i, 41+i]), str(i+1)*64, org) for i in range(3)]
    else:
        base = evidence["pm_ops_retirement_portable_backup"]
        prior = evidence["parallel"]["pm_ops_retirement_replenishment_resume"]
        published = evidence["pm_ops_retirement_held_replenishment"]
        if any(row["origin"] != "synthetic" for row in (base, prior, published)):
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
        source, saved = root / "orphan", root / "separate"
        manifest = FlowStore(root / "index")
        if (manifest.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != digest
                or manifest.backup_retirement_manifest(org, pairs, source, latest_digest=digest,
                                                        **grants).get("digest") != digest):
            raise ValueError("invalid bundle")
        if evidence is None:
            items = [dict(approvedPosition=i, sourceDigest=_indexed_pin(org, [row]), sourcePosition=1)
                     for i, row in enumerate(rows, 1)]
        else:
            items = published["restarted"]["items"]
        raw = _receipt(digest, items)
        pin = sha256(raw).hexdigest()
        pins = dict(approved_digest=digest, receipt_digest=pin)
        absent = FlowStore(source).retirement_source_receipt(org, **pins, **grants)
        if evidence is not None and (prior["resumed"] != dict(published["retry"], status="verified")
                or prior["resumed"]["digest"] != digest or prior["resumed"]["receiptDigest"] != pin
                or prior["absent"] != absent or absent.get("reason") != "unverified_receipt"):
            raise ValueError("different recovery")
        if not FlowStore(saved)._publish(raw):
            raise ValueError("missing separate receipt")

        def repair(name="blocked", tenant=org, copy=saved, **opts):
            return FlowStore(source).repair_retirement_replenishment(
                tenant, copy, root / name, **{**grants, **pins, "expected_items": items, **opts})

        original = {p: p.read_bytes() for p in source.iterdir()}
        alternate = [dict(items[0], sourceDigest="e"*64)] + items[1:]
        changed = _receipt(digest, alternate)
        if not FlowStore(root / "different")._publish(changed):
            raise ValueError("missing control")
        failed = dict(missing=repair(copy=root / "absent"), wrong=repair(expected_items=alternate),
                      other=repair(tenant="elsewhere", allowed_orgs=[org, "elsewhere"]),
                      revoked=repair(allowed_refs=refs[:-1]), stale=repair(approved_digest="0"*64),
                      alternate=repair(copy=root / "different", receipt_digest=sha256(changed).hexdigest()),
                      damaged=repair(copy=root / "different"), nested=repair("orphan/nested"))
        checkpoint = source / "1.checkpoint"
        checkpoint.write_bytes(b"broken")
        failed["corrupt"] = repair()
        checkpoint.write_bytes(original[checkpoint])
        if (any(r["status"] == "repaired" or "receiptDigest" in r for r in failed.values())
                or (root / "blocked").exists()):
            raise ValueError("unsafe repair")

        rename = Path.rename

        def interrupt(path, target):
            if target == root / "interrupted":
                raise OSError("publication failed")
            return rename(path, target)

        with patch.object(Path, "rename", interrupt):
            failed_publish = repair("interrupted")
        retry = repair("retry")
        reopened = FlowStore(root / "retry").retirement_source_receipt(org, **pins, **grants)
        if (failed_publish != dict(status="unavailable", reason="write_error")
                or (root / "interrupted").exists()
                or retry != dict(status="repaired", digest=digest, receiptDigest=pin)
                or reopened != dict(status="verified", items=items)
                or repair("retry").get("reason") != "occupied"
                or {p: p.read_bytes() for p in source.iterdir()} != original or saved.read_bytes() != raw):
            raise ValueError("repair or preservation failed")
        return dict(origin="synthetic", actual="unverified", absent=absent, controls=failed,
                    failed=failed_publish, retry=retry, restarted=reopened)


class RepairTest(unittest.TestCase):
    def test_separate_receipt(self):
        report = sample()
        self.assertEqual([1, 2, 3], [r["approvedPosition"] for r in report["restarted"]["items"]])
        for key in ("other", "revoked"):
            self.assertEqual({"status": "restricted"}, report["controls"][key])
        for key in ("missing", "wrong", "alternate", "damaged"):
            self.assertEqual("unverified_receipt", report["controls"][key]["reason"])
