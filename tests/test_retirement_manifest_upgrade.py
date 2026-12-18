from hashlib import sha256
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


def retirement_upgrade_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_retirement_rebuild"]
    entries = prior["trusted"]
    complete = dict(status="complete", batches=["retired"] * len(entries), unresolved=0, records=[])
    if (prior["origin"] != "synthetic" or prior["retry"]["status"] != "rebuilt"
            or len(entries) < 2 or prior["restarted"] != complete):
        raise ValueError("expected verified synthetic retirement evidence")
    pin = prior["retry"]["digest"]
    org = entries[0]["org"]
    refs = [r["auditRef"] for e in entries for r in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        paths = {}
        for i, entry in enumerate(entries):
            directory = root / str(i)
            directory.mkdir()
            scope = _scope(entry["batch"], entry["partition_digest"], org)
            if _entry(scope, *_prepare(directory, scope)) != entry:
                raise ValueError("synthetic marker mismatch")
            paths[entry["marker_digest"]] = (directory / "backup", directory / "replica")
        old, new = root / "old", root / "new"
        source = FlowStore(old)
        rebuilt = source.rebuild_retirement_manifest(org, entries, paths, latest_digest=pin, **grants)
        if rebuilt != prior["retry"]:
            raise ValueError("unverified inventory")
        original = old.read_bytes()

        def transition(start=old, end=new, organization=org, **changes):
            return FlowStore(start).transition_retirement_manifest(
                organization, paths, end, **dict(dict(grants, latest_digest=pin), **changes))

        restricted = dict(status="restricted")
        revoked = transition(allowed_refs=refs[:-1])
        other = transition(organization="elsewhere", allowed_orgs=[org, "elsewhere"])
        missing = transition(latest_digest=None)
        future = root / "future"
        raw = original.replace(b"manifest.v1", b"manifest.v9")
        FlowStore(future)._publish(raw)
        unsupported = transition(future, latest_digest=sha256(raw).hexdigest())
        damaged = transition(future)
        if (revoked != restricted or other != restricted or missing != dict(status="unknown")
                or unsupported != dict(status="unsupported")
                or damaged != dict(status="unknown", reason="digest_mismatch") or new.exists()):
            raise ValueError("unexpected disclosure or publication")
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = transition()
        if failure != dict(status="unavailable", reason="write_error") or new.exists():
            raise ValueError("unexpected publication")
        retry = transition()
        snapshot = new.read_bytes()
        latest = sha256(snapshot).hexdigest()
        restarted = FlowStore(new).check_retirement_manifest(org, paths, digest=latest, **grants)
        denied = transition(new, old, rollback=True, latest_digest=latest, allowed_refs=[])
        rollback = transition(new, old, rollback=True, latest_digest=latest)
        reverted = FlowStore(old).check_retirement_manifest(org, paths, digest=rollback["digest"], **grants)
        if (retry != dict(status="upgraded", digest=latest) or latest == pin or restarted != complete
                or denied != restricted or rollback != dict(status="rolled_back", digest=pin)
                or reverted != complete):
            raise ValueError("invalid rollback or replay decision")

        # Start another upgrade one generation earlier, then append the last batch in v2.
        legacy = root / "prefix"
        subset = {e["marker_digest"]: paths[e["marker_digest"]] for e in entries[:-1]}
        first = FlowStore(legacy).save_retirement_manifest(org, entries[:-1], **grants)
        upgrade = FlowStore(legacy).transition_retirement_manifest(
            org, subset, root / "indexed", latest_digest=first["digest"], **grants)
        extended = FlowStore(root / "indexed").append_retirement_manifest(
            org, entries[-1], paths, root / "extended", previous_digest=upgrade["digest"],
            latest_digest=upgrade["digest"], **grants)
        stale = transition(root / "extended", legacy, rollback=True, latest_digest=extended["digest"])
        if (extended["digest"] != latest or stale != dict(status="unknown", reason="stale_generation")
                or old.read_bytes() != original or new.read_bytes() != snapshot
                or sha256(legacy.read_bytes()).hexdigest() != first["digest"]):
            raise ValueError("stale generation accepted or source modified")
        return dict(origin="synthetic", actual="unverified", trusted=entries, retry=retry,
                    restarted=restarted, rollback=rollback, reverted=reverted, stale=stale,
                    failure=failure, missing=missing, damaged=damaged, unsupported=unsupported,
                    denied=denied, revoked=revoked, other=other)


class RetirementUpgradeTest(unittest.TestCase):
    def test_upgrade_and_guarded_return(self):
        org = "ridge"
        entries = []
        with TemporaryDirectory(dir=".") as folder:
            for letter, ids in (("c", [9, 15]), ("f", [42, 81, 95]), ("e", [72, 73])):
                directory = Path(folder) / letter
                directory.mkdir()
                scope = _scope(_batch(ids), letter * 64, org)
                entries.append(_entry(scope, *_prepare(directory, scope)))
        prior = dict(origin="synthetic", trusted=entries,
                     retry=dict(status="rebuilt", digest=_pin(org, entries)),
                     restarted=dict(status="complete", batches=["retired"] * 3, unresolved=0, records=[]))
        result = retirement_upgrade_sample(dict(parallel=dict(pm_ops_audit_retirement_rebuild=prior)))
        self.assertEqual(result["reverted"], prior["restarted"])
        self.assertEqual(result["stale"]["reason"], "stale_generation")
