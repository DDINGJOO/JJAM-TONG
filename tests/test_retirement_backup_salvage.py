from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from tests.test_retirement_manifest_downgrade import _complete, _indexed_pin
from tests.test_retirement_portable_backup import retirement_portable_backup_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def retirement_backup_salvage_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_portable_backup"]
    merged = evidence["pm_ops_retirement_manifest_merge"]
    entries = merged["trusted"]
    org = entries[0]["org"]
    pin = _indexed_pin(org, entries)
    if (len(entries) < 2 or merged["origin"] != "synthetic" or prior["origin"] != "synthetic"
            or merged["retry"] != dict(status="merged", digest=pin)
            or prior["digest"] != pin or prior["trusted"] != entries
            or prior["retry"] != dict(status="backed_up", digest=pin)
            or prior["restarted"] != _complete(entries) or merged["restarted"] != prior["restarted"]):
        raise ValueError("expected matching synthetic backup and merge")
    refs = [r["auditRef"] for entry in entries for r in entry["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    options = dict(grants, latest_digest=pin)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        target, failed = root / "recovered", root / "failed"
        with TemporaryDirectory(dir=root) as replicas:
            left, right, older = (Path(replicas) / name for name in ("one", "two", "old"))
            with TemporaryDirectory(dir=root) as original:
                manifest = FlowStore(Path(original) / "index")
                paths = {}
                for i, entry in enumerate(entries):
                    d = Path(original) / str(i)
                    d.mkdir()
                    scope = _scope(entry["batch"], entry["partition_digest"], org)
                    if _entry(scope, *_prepare(d, scope)) != entry:
                        raise ValueError("synthetic checkpoint mismatch")
                    paths[entry["marker_digest"]] = (d / "backup", d / "replica")
                if manifest.save_retirement_manifest(org, entries, indexed=True, **grants).get("digest") != pin:
                    raise ValueError("unverified manifest")
                for path in (left, right):
                    if manifest.backup_retirement_manifest(org, paths, path, **options) != prior["retry"]:
                        raise ValueError("backup mismatch")
                old = FlowStore(Path(original) / "old")
                old_pin = old.save_retirement_manifest(org, entries[:-1], indexed=True, **grants)["digest"]
                paths.pop(entries[-1]["marker_digest"])
                if old.backup_retirement_manifest(org, paths, older, latest_digest=old_pin,
                                                  **grants)["status"] != "backed_up":
                    raise ValueError("older backup unavailable")

            def salvage(source=right, destination=failed, organization=org, **changes):
                return FlowStore(left).salvage_retirement_backup(
                    organization, source, destination, **dict(options, **changes))

            (left / "1.marker").unlink()
            (right / "1.checkpoint").write_bytes(b"bad")
            (right / "2.marker").unlink()
            checkpoint = (right / "2.checkpoint").read_bytes()
            (right / "2.checkpoint").unlink()
            (left / "2.checkpoint").unlink()
            missing = salvage()
            if missing != dict(status="partial", batches=["retired", "unknown"] +
                               ["retired"] * (len(entries)-2), records=[], unresolved=1):
                raise ValueError("unrecoverable pair accepted")
            (left / "2.checkpoint").write_bytes(checkpoint)
            (left / "2.checkpoint").chmod(0o600)

            def snapshot():
                return {p: p.read_bytes() for d in (left, right, older) for p in d.iterdir()}

            before = snapshot()
            mismatch = salvage(older)
            denied = salvage(allowed_refs=refs[:-1])
            other = salvage(organization="other", allowed_orgs=["other", org])
            occupied = salvage(destination=left)
            nested = salvage(destination=right / "new")
            if (mismatch != dict(status="unknown", reason="digest_mismatch")
                    or denied != dict(status="restricted") or other != denied
                    or occupied != dict(status="unavailable", reason="occupied")
                    or nested != dict(status="unavailable", reason="inside_source")):
                raise ValueError("invalid recovery accepted")
            with patch.object(FlowStore, "_publish", side_effect=OSError):
                failure = salvage()
            if failure != dict(status="unavailable", reason="write_error") or failed.exists():
                raise ValueError("incomplete recovery published")
            retry = salvage(destination=target)
            if retry != prior["retry"] or snapshot() != before:
                raise ValueError("source changed or retry failed")
        restarted = FlowStore(target).check_retirement_backup(org, **options)
        if restarted != prior["restarted"]:
            raise ValueError("replay guard mismatch")
        return dict(origin="synthetic", actual="unverified", trusted=entries, digest=pin,
                    missing=missing, mismatch=mismatch, denied=denied, other=other,
                    occupied=occupied, nested=nested, failure=failure, retry=retry, restarted=restarted)


class RetirementBackupSalvageTest(unittest.TestCase):
    def test_recover_with_complementary_losses(self):
        org = "harvest"
        entries = []
        for i, part in enumerate("af"):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([401+i, 501+i]), part * 64, org)
                entries.append(_entry(scope, *_prepare(Path(folder), scope)))
        merged = dict(origin="synthetic", trusted=entries, restarted=_complete(entries),
                      retry=dict(status="merged", digest=_indexed_pin(org, entries)))
        evidence = dict(pm_ops_retirement_manifest_merge=merged)
        backup = retirement_portable_backup_sample(evidence)
        evidence["parallel"] = dict(pm_ops_retirement_portable_backup=backup)
        result = retirement_backup_salvage_sample(evidence)
        self.assertEqual(result["restarted"], _complete(entries))
        self.assertEqual(result["missing"]["unresolved"], 1)
        backup["digest"] = "0"*64
        with self.assertRaises(ValueError):
            retirement_backup_salvage_sample(evidence)
