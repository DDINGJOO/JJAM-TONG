from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from tests.test_retirement_manifest_downgrade import _complete, _indexed_pin
from jjamtong.tools.evidence_web.flow_store import FlowStore


def retirement_backup_reindex_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_backup_salvage"]
    retained = evidence["pm_ops_retirement_portable_backup"]
    entries, pin = prior["trusted"], retained["digest"]
    org = entries[0]["org"]
    if (len(entries) < 2 or retained["origin"] != "synthetic" or prior["origin"] != "synthetic"
            or retained["trusted"] != entries or pin != _indexed_pin(org, entries)
            or prior["digest"] != pin or prior["retry"] != dict(status="backed_up", digest=pin)
            or prior["restarted"] != _complete(entries)):
        raise ValueError("expected independently pinned synthetic inventory")
    refs = [r["auditRef"] for entry in entries for r in entry["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    options = dict(grants, latest_digest=pin)
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        target, failed = root / "retry", root / "failed"
        with TemporaryDirectory(dir=root) as source:
            base = Path(source)
            index = FlowStore(base / "retained")
            left, right = base / "first", base / "second"
            with TemporaryDirectory(dir=base) as original:
                paths = {}
                for i, entry in enumerate(entries):
                    folder = Path(original) / str(i)
                    folder.mkdir()
                    scope = _scope(entry["batch"], entry["partition_digest"], org)
                    if _entry(scope, *_prepare(folder, scope)) != entry:
                        raise ValueError("checkpoint differs from retained inventory")
                    paths[entry["marker_digest"]] = (folder / "backup", folder / "replica")
                if index.save_retirement_manifest(org, entries, indexed=True, **grants).get("digest") != pin:
                    raise ValueError("wrong inventory")
                for bundle in (left, right):
                    if index.backup_retirement_manifest(org, paths, bundle, **options) != prior["retry"]:
                        raise ValueError("wrong backup")

            def recover(store=index, destination=failed, organization=org, **changes):
                return store.reindex_retirement_backup(
                    organization, left, right, destination, **dict(options, **changes))

            (left / "manifest").unlink()
            if recover() != dict(status="unknown", reason="manifest_present"):
                raise ValueError("ignored surviving manifest")
            (right / "manifest").unlink()
            (left / "1.marker").unlink()
            (right / "1.checkpoint").unlink()
            (right / "2.marker").unlink()
            marker = left / "2.marker"
            saved = marker.read_bytes()
            marker.write_bytes(b"damaged")
            damaged = recover()
            if (damaged != dict(status="partial", batches=["retired", "unknown"] +
                                ["retired"] * (len(entries)-2), records=[], unresolved=1)
                    or failed.exists() or marker.read_bytes() != b"damaged"):
                raise ValueError("incomplete recovery")
            marker.write_bytes(saved)

            def snapshot():
                return {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}

            before = snapshot()
            missing = recover(FlowStore(base / "missing"))
            stale = recover(latest_digest=_indexed_pin(org, entries[:-1]))
            other = recover(organization="other", allowed_orgs=[org, "other"])
            denied = recover(allowed_refs=refs[:-1])
            occupied = recover(destination=right)
            nested = recover(destination=left / "out")
            if (missing != dict(status="unknown") or stale != dict(status="unknown", reason="digest_mismatch")
                    or other != dict(status="restricted") or denied != other
                    or occupied != dict(status="unavailable", reason="occupied")
                    or nested != dict(status="unavailable", reason="inside_source")):
                raise ValueError("invalid reindex accepted")
            publish = FlowStore._publish

            def fail_manifest(store, raw):
                if store.path.name == "manifest":
                    raise OSError("injected manifest write failure")
                return publish(store, raw)

            with patch.object(FlowStore, "_publish", fail_manifest):
                failure = recover()
            if failure != dict(status="unavailable", reason="write_error") or failed.exists():
                raise ValueError("published staging files")
            retry = recover(destination=target)
            if retry != prior["retry"] or snapshot() != before:
                raise ValueError("changed sources or failed retry")
        restarted = FlowStore(target).check_retirement_backup(org, **options)
        if restarted != prior["restarted"]:
            raise ValueError("replay guard mismatch")
        return dict(origin="synthetic", actual="unverified", digest=pin, trusted=entries,
                    damaged=damaged, missing=missing, stale=stale, other=other, denied=denied,
                    occupied=occupied, nested=nested, failure=failure, retry=retry, restarted=restarted)


class RetirementBackupReindexTest(unittest.TestCase):
    def test_restore_without_either_bundle_index(self):
        entries = []
        org = "estuary"
        for i, part in enumerate("bdc"):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([351+i, 451+i]), part * 64, org)
                entries.append(_entry(scope, *_prepare(Path(folder), scope)))
        pin = _indexed_pin(org, entries)
        retained = dict(origin="synthetic", trusted=entries, digest=pin)
        prior = dict(retained, retry=dict(status="backed_up", digest=pin), restarted=_complete(entries))
        evidence = dict(pm_ops_retirement_portable_backup=retained,
                        parallel=dict(pm_ops_retirement_backup_salvage=prior))
        result = retirement_backup_reindex_sample(evidence)
        self.assertEqual(result["restarted"], _complete(entries))
        self.assertEqual(result["damaged"]["unresolved"], 1)
        retained["digest"] = "0"*64
        with self.assertRaises(ValueError):
            retirement_backup_reindex_sample(evidence)
