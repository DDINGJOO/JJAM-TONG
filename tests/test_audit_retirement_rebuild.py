from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _pin(org, entries):
    manifest = dict(schema="jjamtong.audit-retirement-manifest.v1", organization=org, entries=entries)
    return sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def retirement_rebuild_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_retirement_failover"]
    entries = prior["trusted"]
    if (prior["origin"] != "synthetic" or prior["retry"]["status"] != "recovered"
            or len(entries) < 2 or prior["restarted"] != dict(
                status="complete", batches=["retired"] * len(entries), unresolved=0, records=[])):
        raise ValueError("expected a verified synthetic inventory")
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
                raise ValueError("unexpected retirement marker")
            paths[entry["marker_digest"]] = (directory / "backup", directory / "replica")
        target = root / "rebuilt"
        old = root / "damaged"
        old.write_bytes(b"{")
        sources = [old] + [p for pair in paths.values() for p in pair]
        before = [p.read_bytes() for p in sources]

        def rebuild(items=entries, organization=org, restored=paths, destination=target, **changes):
            options = dict(grants, latest_digest=pin)
            return FlowStore(destination).rebuild_retirement_manifest(
                organization, items, restored, **dict(options, **changes))

        subset = {e["marker_digest"]: paths[e["marker_digest"]] for e in entries[:-1]}
        mismatch = dict(status="unknown", reason="digest_mismatch")
        restricted = dict(status="restricted")
        omitted = rebuild(entries[:-1], restored=subset)
        duplicate = rebuild(entries + entries[:1])
        reordered = rebuild(entries[::-1])
        tampered = rebuild([dict(entries[0], checkpoint_digest="0" * 64)] + entries[1:])
        outdated = rebuild(latest_digest=_pin(org, entries[:-1]))
        missing = rebuild(latest_digest=None)
        revoked = rebuild(allowed_refs=refs[:-1])
        other = rebuild(organization="other-org", allowed_orgs=[org, "other-org"])
        partial = rebuild(restored=subset)
        if (omitted != mismatch or reordered != mismatch or outdated != mismatch
                or duplicate != dict(status="conflict") or tampered["status"] != "partial"
                or partial["status"] != "partial" or partial["unresolved"] != 1
                or revoked != restricted or other != restricted
                or missing != dict(status="unknown", reason="missing_latest") or target.exists()):
            raise ValueError("invalid rebuild decision")
        occupied = rebuild(destination=old)
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = rebuild()
        if (occupied != dict(status="unavailable", reason="occupied")
                or failure != dict(status="unavailable", reason="write_error")
                or target.exists() or before != [p.read_bytes() for p in sources]):
            raise ValueError("failed publication changed an input")
        retry = rebuild()
        restart = FlowStore(target)
        restarted = restart.check_retirement_manifest(org, paths, digest=pin, **grants)
        denied = restart.check_retirement_manifest(org, paths, digest=pin,
                                                   allowed_orgs=[org], allowed_refs=[])
        if (retry != dict(status="rebuilt", digest=pin) or restarted != prior["restarted"]
                or denied != restricted or before != [p.read_bytes() for p in sources]):
            raise ValueError("unexpected replay decision")
        return dict(origin="synthetic", actual="unverified", trusted=entries, omitted=omitted,
                    duplicate=duplicate, reordered=reordered, tampered=tampered, outdated=outdated,
                    missing=missing, revoked=revoked, other=other, partial=partial, failure=failure,
                    occupied=occupied, retry=retry, restarted=restarted, denied=denied)


class RetirementRebuildTest(unittest.TestCase):
    def test_rebuild_without_manifest_copies(self):
        org = "valley"
        entries = []
        with TemporaryDirectory(dir=".") as folder:
            for letter, ids in (("b", [3, 9]), ("d", [8, 16, 17]), ("a", [23, 57])):
                directory = Path(folder) / letter
                directory.mkdir()
                scope = _scope(_batch(ids), letter * 64, org)
                entries.append(_entry(scope, *_prepare(directory, scope)))
        prior = dict(origin="synthetic", trusted=entries,
                     retry=dict(status="recovered", digest=_pin(org, entries)),
                     restarted=dict(status="complete", batches=["retired"] * 3, unresolved=0, records=[]))
        result = retirement_rebuild_sample(dict(parallel=dict(pm_ops_audit_retirement_failover=prior)))
        self.assertEqual(result["restarted"], prior["restarted"])
        self.assertEqual(result["retry"]["digest"], prior["retry"]["digest"])
