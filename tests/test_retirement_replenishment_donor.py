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
        prior = evidence["parallel"]["pm_ops_retirement_replenishment_reindex"]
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
            raise ValueError("unverified reindex")
        if not FlowStore(saved)._publish(raw):
            raise ValueError("missing separate receipt")

        def recover(tenant=org, destination=target, index=manifest.path, **options):
            return FlowStore(left).salvage_retirement_replenishment(
                tenant, right, saved, destination, saved_manifest=index,
                **{**args, "donor": donor, "expected_items": items, **options})

        for side in (left, right):
            (side / "manifest").unlink()
            (side / "2.marker").unlink()
        (left / "1.checkpoint").unlink()
        (right / "1.marker").unlink()
        # No complete pair in the donor. Valid local fragments must win.
        for path in donor.iterdir():
            if path.name not in ("manifest", "2.marker"):
                path.unlink()
        controls = dict(no_donor=recover(donor=None), absent=recover(donor=root / "absent"),
                        nested=recover(destination=donor / "inside"))
        fragment = donor / "2.marker"
        intact = fragment.read_bytes()
        fragment.unlink()
        controls["missing"] = recover()
        if not FlowStore(fragment)._publish(b"damaged"):
            raise ValueError("cannot stage damaged fragment")
        controls["damaged"] = recover()
        fragment.write_bytes(intact)
        index = donor / "manifest"
        original_index = index.read_bytes()
        other = FlowStore(root / "different")
        other.save_retirement_manifest(org, rows[:-1], indexed=True, **grants)
        index.write_bytes(other.path.read_bytes())
        controls["stale"] = recover()
        index.write_bytes(original_index)
        controls.update(other=recover(tenant="another", allowed_orgs=[org, "another"]),
                        revoked=recover(allowed_refs=refs[:-1]), bad_pin=recover(receipt_digest="0"*64),
                        mismatch=recover(expected_items=[dict(items[0], sourceDigest="0"*64)] + items[1:]))
        if target.exists() or (donor / "inside").exists() or any(
                r["status"] == "repaired" or "receiptDigest" in r for r in controls.values()):
            raise ValueError("unexpected publication")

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
            raise ValueError("failed salvage changed a source")
        retry = recover()
        restarted = FlowStore(target).retirement_source_receipt(org, **args)
        if (retry != dict(status="repaired", digest=digest, receiptDigest=pin)
                or restarted != dict(status="verified", items=items) or snapshot() != original
                or saved.read_bytes() != raw or recover().get("reason") != "occupied"):
            raise ValueError("recovery mismatch")
        return dict(origin="synthetic", actual="unverified", failed=failed, controls=controls,
                    retry=retry, restarted=restarted)


class DonorTest(unittest.TestCase):
    def test_common_loss(self):
        report = sample()
        self.assertEqual([1, 2, 3], [row["approvedPosition"] for row in report["restarted"]["items"]])
        controls = report["controls"]
        self.assertEqual("missing_donor", controls["absent"]["reason"])
        for key in ("no_donor", "missing", "damaged"):
            self.assertEqual("partial", controls[key]["status"])
        self.assertEqual("digest_mismatch", controls["stale"]["reason"])
        self.assertEqual("inside_source", controls["nested"]["reason"])
        for key in ("other", "revoked"):
            self.assertEqual(dict(status="restricted"), controls[key])
        for key in ("bad_pin", "mismatch"):
            self.assertEqual("unverified_receipt", controls[key]["reason"])
