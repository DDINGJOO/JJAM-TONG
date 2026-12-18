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


def retirement_backup_refresh_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_backup_reindex"]
    entries = prior["trusted"]
    org, pin = entries[0]["org"], prior["digest"]
    expected = dict(status="backed_up", digest=pin)
    if (prior["origin"] != "synthetic" or prior["retry"] != expected
            or pin != _indexed_pin(org, entries) or prior["restarted"] != _complete(entries)):
        raise ValueError("expected a pinned synthetic recovery")

    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        target, failed = root / "next", root / "failed"
        with TemporaryDirectory(dir=root) as folder:
            base = Path(folder)
            previous = base / "previous"
            scope = _scope(_batch([770051, 770052]), "e"*64, org)
            addition = _entry(scope, *_prepare(base, scope))
            pairs = {addition["marker_digest"]: (base / "backup", base / "replica")}
            expanded = entries + [addition]
            refs = [r["auditRef"] for e in expanded for r in e["batch"]["records"]]
            grants = dict(allowed_orgs=[org], allowed_refs=refs)
            options = dict(grants, latest_digest=pin)
            with TemporaryDirectory(dir=base) as source:
                original = Path(source)
                index = FlowStore(original / "index")
                left, right = original / "left", original / "right"
                left.mkdir()
                right.mkdir()
                for i, entry in enumerate(entries, 1):
                    part = original / str(i)
                    part.mkdir()
                    scope = _scope(entry["batch"], entry["partition_digest"], org)
                    if _entry(scope, *_prepare(part, scope)) != entry:
                        raise ValueError("retained pair mismatch")
                    (part / "backup").rename(left / f"{i}.checkpoint")
                    (part / "replica").rename(right / f"{i}.marker")
                if (index.save_retirement_manifest(org, entries, indexed=True, **grants).get("digest") != pin
                        or index.reindex_retirement_backup(org, left, right, previous, **options) != expected):
                    raise ValueError("could not reproduce recovered generation")

            def refresh(destination=failed, organization=org, additions=None, new_pairs=pairs, **changes):
                return FlowStore(previous).refresh_retirement_backup(
                    organization, [addition] if additions is None else additions,
                    new_pairs, destination, **dict(options, **changes))

            def snapshot():
                return {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}

            before = snapshot()
            marker = previous / "1.marker"
            marker.rename(base / "detached")
            missing = refresh()
            (base / "detached").rename(marker)
            conflict = refresh(additions=[entries[0]], new_pairs={})
            stale = refresh(latest_digest=_indexed_pin(org, entries[:-1]))
            other = refresh(organization="other", allowed_orgs=[org, "other"])
            denied = refresh(allowed_refs=refs[1:])
            if (missing.get("status") != "partial" or missing.get("unresolved") != 1
                    or conflict != dict(status="conflict") or stale.get("reason") != "digest_mismatch"
                    or other != dict(status="restricted") or denied != other
                    or refresh(new_pairs={}).get("status") != "partial"
                    or refresh(destination=previous / "nested").get("reason") != "inside_source"
                    or refresh(destination=previous).get("reason") != "occupied" or failed.exists()):
                raise ValueError("invalid generation accepted")

            publish = FlowStore._publish

            def fail_manifest(store, raw):
                if store.path.name == "manifest":
                    raise OSError("injected final write failure")
                return publish(store, raw)

            with patch.object(FlowStore, "_publish", fail_manifest):
                failure = refresh()
            if failure != dict(status="unavailable", reason="write_error") or failed.exists():
                raise ValueError("incomplete generation published")
            retry = refresh(destination=target)
            digest = _indexed_pin(org, expanded)
            if (retry != dict(status="backed_up", digest=digest) or snapshot() != before
                    or FlowStore(previous).check_retirement_backup(org, **options) != prior["restarted"]):
                raise ValueError("old generation changed or retry failed")
        restarted = FlowStore(target).check_retirement_backup(org, latest_digest=digest, **grants)
        if restarted != _complete(expanded):
            raise ValueError("successor requires source or permits replay")
        return dict(origin="synthetic", actual="unverified", previousDigest=pin, digest=digest,
                    trusted=expanded, missing=missing, conflict=conflict, stale=stale, other=other,
                    denied=denied, failure=failure, retry=retry, restarted=restarted)


class RetirementBackupRefreshTest(unittest.TestCase):
    def test_independent_successor(self):
        org = "tidal"
        with TemporaryDirectory(dir=".") as directory:
            scope = _scope(_batch([441, 452]), "b"*64, org)
            entries = [_entry(scope, *_prepare(Path(directory), scope))]
        pin = _indexed_pin(org, entries)
        prior = dict(origin="synthetic", trusted=entries, digest=pin,
                     retry=dict(status="backed_up", digest=pin), restarted=_complete(entries))
        evidence = dict(parallel=dict(pm_ops_retirement_backup_reindex=prior))
        result = retirement_backup_refresh_sample(evidence)
        self.assertEqual(result["restarted"], _complete(result["trusted"]))
        self.assertEqual(result["trusted"][:-1], entries)
        self.assertNotEqual(result["digest"], pin)
        prior["digest"] = "0"*64
        with self.assertRaises(ValueError):
            retirement_backup_refresh_sample(evidence)
