from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_rebuild import _pin
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _indexed_pin(org, entries):
    doc = dict(schema="jjamtong.audit-retirement-manifest.v2", organization=org,
               entries=entries, legacyDigest=_pin(org, entries))
    return sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _complete(entries):
    return dict(status="complete", batches=["retired"] * len(entries), unresolved=0, records=[])


def retirement_downgrade_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_manifest_upgrade"]
    entries = prior["trusted"]
    org = entries[0]["org"]
    pin = _indexed_pin(org, entries)
    if (prior["origin"] != "synthetic" or prior["restarted"] != _complete(entries)
            or prior["retry"] != dict(status="upgraded", digest=pin)
            or prior["rollback"] != dict(status="rolled_back", digest=_pin(org, entries))):
        raise ValueError("expected verified synthetic v2 inventory")
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        paths = {}

        def prepare(scope):
            directory = root / str(len(paths))
            directory.mkdir()
            item = _entry(scope, *_prepare(directory, scope))
            paths[item["marker_digest"]] = (directory / "backup", directory / "replica")
            return item

        for entry in entries:
            if prepare(_scope(entry["batch"], entry["partition_digest"], org)) != entry:
                raise ValueError("synthetic marker mismatch")
        addition = prepare(_scope(_batch([95431, 95432]), "b" * 64, org))
        expanded = entries + [addition]
        refs = [row["auditRef"] for e in expanded for row in e["batch"]["records"]]
        grants = dict(allowed_orgs=[org], allowed_refs=refs)
        old, base, latest, target = (root / k for k in ("old", "base", "latest", "target"))
        saved = FlowStore(old).save_retirement_manifest(org, entries, **grants)
        indexed = FlowStore(base).save_retirement_manifest(org, entries, indexed=True, **grants)
        if saved["digest"] != prior["rollback"]["digest"] or indexed["digest"] != pin:
            raise ValueError("previous pins differ")
        appended = FlowStore(base).append_retirement_manifest(
            org, addition, paths, latest, previous_digest=pin, latest_digest=pin, **grants)
        current = _indexed_pin(org, expanded)
        if appended != dict(status="saved", digest=current):
            raise ValueError("unexpected v2 extension")
        snapshots = [p.read_bytes() for p in (old, base, latest)]
        args = dict(grants, latest_digest=current)

        def export(source=latest, dest=target, organization=org, **changes):
            return FlowStore(source).export_legacy_retirement_manifest(
                organization, paths, dest, **dict(args, **changes))

        restricted = dict(status="restricted")
        denied = export(allowed_refs=refs[:-1])
        other = export(organization="second", allowed_orgs=[org, "second"])
        missing = export(latest_digest=None)
        stale = export(latest_digest=pin)
        unsupported = export(old, latest_digest=saved["digest"])
        altered = root / "altered"
        raw = snapshots[-1].replace(b"legacyDigest", b"legacyDigEst")
        FlowStore(altered)._publish(raw)
        damaged = export(altered)
        if (denied != restricted or other != restricted or missing != dict(status="unknown")
                or stale != dict(status="unknown", reason="digest_mismatch") or damaged != stale
                or unsupported != dict(status="unsupported") or target.exists()):
            raise ValueError("unexpected disclosure or publication")
        occupied = export(dest=old)
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = export()
        if (occupied != dict(status="unavailable", reason="occupied")
                or failure != dict(status="unavailable", reason="write_error") or target.exists()):
            raise ValueError("unsafe export")
        retry = export()
        expected = _pin(org, expanded)
        if retry != dict(status="exported", digest=expected):
            raise ValueError("legacy copy omitted a generation")
        source = FlowStore(latest)
        revoked = source.transition_retirement_manifest(
            org, paths, target, rollback=True, **dict(args, allowed_refs=[]))
        rollback = source.transition_retirement_manifest(org, paths, target, rollback=True, **args)
        restarted = FlowStore(target).check_retirement_manifest(org, paths, digest=expected, **grants)
        if (revoked != restricted or rollback != dict(status="rolled_back", digest=expected)
                or restarted != _complete(expanded)
                or snapshots != [p.read_bytes() for p in (old, base, latest)]):
            raise ValueError("source modified or replay not blocked")
        return dict(origin="synthetic", actual="unverified", trusted=expanded, appended=appended,
                    retry=retry, restarted=restarted, rollback=rollback, revoked=revoked,
                    denied=denied, other=other, missing=missing, stale=stale, damaged=damaged,
                    unsupported=unsupported, occupied=occupied, failure=failure)


class RetirementDowngradeTest(unittest.TestCase):
    def test_export_all_retirements_before_rollback(self):
        org = "willow"
        with TemporaryDirectory(dir=".") as folder:
            scope = _scope(_batch([312, 713, 824]), "d" * 64, org)
            entries = [_entry(scope, *_prepare(Path(folder), scope))]
        prior = dict(origin="synthetic", trusted=entries, restarted=_complete(entries),
                     retry=dict(status="upgraded", digest=_indexed_pin(org, entries)),
                     rollback=dict(status="rolled_back", digest=_pin(org, entries)))
        result = retirement_downgrade_sample(dict(parallel=dict(pm_ops_retirement_manifest_upgrade=prior)))
        self.assertEqual(result["restarted"]["batches"], ["retired", "retired"])
        self.assertNotEqual(result["rollback"]["digest"], prior["rollback"]["digest"])
        self.assertEqual(result["retry"]["digest"], result["rollback"]["digest"])
