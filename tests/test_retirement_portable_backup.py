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


def retirement_portable_backup_sample(evidence):
    prior = evidence["pm_ops_retirement_manifest_merge"]
    entries = prior["trusted"]
    org = entries[0]["org"]
    pin = _indexed_pin(org, entries)
    if (prior["origin"] != "synthetic" or prior["restarted"] != _complete(entries)
            or prior["retry"] != dict(status="merged", digest=pin)):
        raise ValueError("expected a verified synthetic merge")
    refs = [r["auditRef"] for entry in entries for r in entry["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    options = dict(grants, latest_digest=pin)
    with TemporaryDirectory(dir=".") as parent:
        target = Path(parent) / "new-location"
        failed = Path(parent) / "failed"
        with TemporaryDirectory(dir=parent) as folder:
            root = Path(folder)
            manifest = FlowStore(root / "inventory")
            if manifest.save_retirement_manifest(org, entries, indexed=True, **grants).get("digest") != pin:
                raise ValueError("merge digest mismatch")
            paths = {}
            for i, entry in enumerate(entries):
                d = root / str(i)
                d.mkdir()
                scope = _scope(entry["batch"], entry["partition_digest"], org)
                if _entry(scope, *_prepare(d, scope)) != entry:
                    raise ValueError("synthetic checkpoint mismatch")
                paths[entry["marker_digest"]] = (d / "backup", d / "replica")
            originals = [manifest.path, *(p for pair in paths.values() for p in pair)]
            before = [p.read_bytes() for p in originals]

            def backup(destination=failed, organization=org, **changes):
                return manifest.backup_retirement_manifest(
                    organization, paths, destination, **dict(options, **changes))

            missing = manifest.backup_retirement_manifest(org, {}, failed, **options)
            broken = root / "corrupt"
            broken.write_bytes(b"corrupt")
            broken.chmod(0o600)
            key = entries[-1]["marker_digest"]
            corrupt = manifest.backup_retirement_manifest(
                org, {**paths, key: (paths[key][0], broken)}, failed, **options)
            if missing["status"] != "partial" or corrupt["status"] != "partial" or failed.exists():
                raise ValueError("incomplete source accepted")
            stale = backup(latest_digest="0"*64)
            denied = backup(allowed_refs=refs[:-1])
            other = backup(organization="other", allowed_orgs=["other", org])
            if (denied != dict(status="restricted") or other != denied or failed.exists()
                    or stale != dict(status="unknown", reason="digest_mismatch")):
                raise ValueError("unauthorized backup")
            occupied = backup(manifest.path)
            publish = FlowStore._publish

            def fail_manifest(store, raw):
                if store.path.name == "manifest":
                    raise OSError("interrupted after copying pairs")
                return publish(store, raw)

            with patch.object(FlowStore, "_publish", fail_manifest):
                failure = backup()
            if (occupied != dict(status="unavailable", reason="occupied") or failed.exists()
                    or failure != dict(status="unavailable", reason="write_error")):
                raise ValueError("failed backup published")
            retry = backup(target)
            if (retry != dict(status="backed_up", digest=pin) or backup(target) != occupied
                    or before != [p.read_bytes() for p in originals]
                    or any(copy.samefile(p) for copy in target.iterdir() for p in originals)):
                raise ValueError("independent backup required")
        # The source tree no longer exists.
        def reopen(organization=org, **changes):
            return FlowStore(target).check_retirement_backup(organization, **dict(options, **changes))

        restarted = reopen()
        if (restarted != _complete(entries) or reopen(allowed_refs=[]) != denied
                or reopen("other", allowed_orgs=["other"]) != denied
                or reopen(latest_digest="0"*64) != stale):
            raise ValueError("incorrect restored replay guard")
        (target / "1.marker").unlink()
        partial = reopen()
        if partial["status"] != "partial" or partial["unresolved"] != 1:
            raise ValueError("missing backup marker accepted")
        return dict(origin="synthetic", actual="unverified", trusted=entries, digest=pin,
                    missing=missing, corrupt=corrupt, stale=stale, denied=denied, other=other,
                    occupied=occupied, failure=failure, retry=retry, restarted=restarted,
                    partial=partial)


class PortableBackupTest(unittest.TestCase):
    def test_reopen_without_sources(self):
        org = "orchard"
        entries = []
        for i, part in enumerate("ae"):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([800+i, 900+i, 930+i]), part * 64, org)
                entries.append(_entry(scope, *_prepare(Path(folder), scope)))
        prior = dict(origin="synthetic", trusted=entries, restarted=_complete(entries),
                     retry=dict(status="merged", digest=_indexed_pin(org, entries)))
        result = retirement_portable_backup_sample(dict(pm_ops_retirement_manifest_merge=prior))
        self.assertEqual(result["restarted"]["batches"], ["retired", "retired"])
        self.assertEqual(result["partial"]["batches"], ["unknown", "retired"])
