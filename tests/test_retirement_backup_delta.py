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


def retirement_backup_delta_sample(evidence, count=1):
    prior = evidence["parallel"]["pm_ops_retirement_backup_refresh"]
    entries = prior["trusted"]
    org, latest, base = entries[0]["org"], prior["digest"], prior["previousDigest"]
    earlier = entries[:-count]
    if (prior["origin"] != "synthetic" or prior["retry"] != dict(status="backed_up", digest=latest)
            or prior["restarted"] != _complete(entries) or latest != _indexed_pin(org, entries)
            or base != _indexed_pin(org, earlier)):
        raise ValueError("expected independent generation pins")
    refs = [r["auditRef"] for e in entries for r in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    options = dict(grants, base_digest=base, latest_digest=latest)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        old, delta, failed, target = (root / name for name in ("old", "delta", "failed", "target"))
        with TemporaryDirectory(dir=root) as scratch:
            source = Path(scratch)
            pairs = {}
            for i, entry in enumerate(entries):
                part = source / str(i)
                part.mkdir()
                scope = _scope(entry["batch"], entry["partition_digest"], org)
                if _entry(scope, *_prepare(part, scope)) != entry:
                    raise ValueError("unmatched source")
                pairs[entry["marker_digest"]] = (part / "backup", part / "replica")
            for name, group, dest, pin in (("base", earlier, old, base),
                                           ("latest", entries, source / "full", latest)):
                index = FlowStore(source / name)
                selected = {e["marker_digest"]: pairs[e["marker_digest"]] for e in group}
                if (index.save_retirement_manifest(org, group, indexed=True, **grants).get("digest") != pin
                        or index.backup_retirement_manifest(
                            org, selected, dest, latest_digest=pin, **grants).get("digest") != pin):
                    raise ValueError("generation mismatch")
            full = FlowStore(source / "full")
            wrong = full.export_retirement_delta(org, len(earlier), failed, **dict(options, base_digest=latest))
            sent = full.export_retirement_delta(org, len(earlier), delta, **options)
            expected = _indexed_pin(org, entries[-count:])
            names = {f"{i}.{kind}" for i in range(1, count + 1) for kind in ("checkpoint", "marker")}
            if (wrong.get("reason") != "base_mismatch" or failed.exists()
                    or sent != dict(status="backed_up", digest=expected)
                    or {p.name for p in delta.iterdir()} != names | {"manifest"}):
                raise ValueError("unexpected delta contents")

        def recover(destination=failed, organization=org, **changes):
            return FlowStore(old).apply_retirement_delta(
                organization, delta, destination, delta_digest=expected, **dict(options, **changes))

        def snapshot():
            return {p: p.read_bytes() for d in (old, delta) for p in d.iterdir()}

        before = snapshot()
        marker = delta / "1.marker"
        marker.unlink()
        missing = recover()
        marker.write_bytes(b"corrupt")
        marker.chmod(0o600)
        corrupt = recover()
        marker.write_bytes(before[marker])
        stale = recover(base_digest=latest)
        mismatch = recover(latest_digest=base)
        other = recover(organization="elsewhere", allowed_orgs=[org, "elsewhere"])
        denied = recover(allowed_refs=refs[:-1])
        if (missing.get("status") != "partial" or corrupt.get("status") != "partial"
                or stale.get("reason") != "digest_mismatch" or mismatch != stale
                or denied != dict(status="restricted") or other != denied or failed.exists()):
            raise ValueError("invalid recovery accepted")
        publish = FlowStore._publish

        def fail_manifest(store, raw):
            if store.path.name == "manifest":
                raise OSError("injected publish failure")
            return publish(store, raw)

        with patch.object(FlowStore, "_publish", fail_manifest):
            failure = recover()
        if failure != dict(status="unavailable", reason="write_error") or failed.exists():
            raise ValueError("incomplete recovery published")
        retry = recover(target)
        if retry != prior["retry"] or snapshot() != before:
            raise ValueError("retry failed or sources changed")
        old.rename(root / "detached-base")
        delta.rename(root / "detached-delta")
        restarted = FlowStore(target).check_retirement_backup(org, latest_digest=latest, **grants)
        if restarted != prior["restarted"]:
            raise ValueError("replay guard mismatch")
        return dict(origin="synthetic", actual="unverified", trusted=entries, previousDigest=base,
                    digest=latest, deltaDigest=expected, transferred=count, missing=missing,
                    corrupt=corrupt, stale=stale, mismatch=mismatch, other=other, denied=denied,
                    failure=failure, retry=retry, restarted=restarted)


class RetirementBackupDeltaTest(unittest.TestCase):
    def test_two_new_pairs(self):
        org, entries = "forest", []
        for i in range(3):
            with TemporaryDirectory(dir=".") as directory:
                scope = _scope(_batch([101 + i, 201 + i]), str(i + 1)*64, org)
                entries.append(_entry(scope, *_prepare(Path(directory), scope)))
        pin = _indexed_pin(org, entries)
        prior = dict(origin="synthetic", trusted=entries, digest=pin,
                     previousDigest=_indexed_pin(org, entries[:1]),
                     retry=dict(status="backed_up", digest=pin), restarted=_complete(entries))
        evidence = dict(parallel=dict(pm_ops_retirement_backup_refresh=prior))
        result = retirement_backup_delta_sample(evidence, count=2)
        self.assertEqual(result["restarted"], _complete(entries))
        self.assertEqual(result["deltaDigest"], _indexed_pin(org, entries[1:]))
        prior["previousDigest"] = pin
        with self.assertRaises(ValueError):
            retirement_backup_delta_sample(evidence, count=2)
