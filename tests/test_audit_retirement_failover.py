from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def retirement_failover_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_retirement_append"]
    trusted = prior["trusted"]
    if (prior["origin"] != "synthetic" or len(trusted) < 2 or prior["restarted"] != dict(
            status="complete", batches=["retired"] * len(trusted), unresolved=0, records=[])):
        raise ValueError("expected synthetic retirement inventory")
    pin = prior["saved"]["digest"]
    org = trusted[0]["org"]
    refs = [r["auditRef"] for entry in trusted for r in entry["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        paths = {}
        for index, entry in enumerate(trusted):
            folder = root / str(index)
            folder.mkdir()
            scope = _scope(entry["batch"], entry["partition_digest"], org)
            if _entry(scope, *_prepare(folder, scope)) != entry:
                raise ValueError("retirement entry changed")
            paths[entry["marker_digest"]] = (folder / "backup", folder / "replica")
        bad, old, good, copy, target = (root / n for n in ("damaged", "old", "good", "copy", "new"))
        for path in (bad, good, copy):
            if FlowStore(path).save_retirement_manifest(org, trusted, **grants) != prior["saved"]:
                raise ValueError("latest generation mismatch")
        bad.write_bytes(b"{")
        if FlowStore(old).save_retirement_manifest(org, trusted[:-1], **grants)["digest"] != prior["previousDigest"]:
            raise ValueError("previous generation mismatch")
        backups = [bad, old, good, copy]
        before = [p.read_bytes() for p in backups]

        def recover(candidates=backups, organization=org, restored=paths, destination=target, **changes):
            options = dict(grants, latest_digest=pin)
            return FlowStore(destination).failover_retirement_manifest(
                organization, candidates, restored, **dict(options, **changes))

        missing = recover(latest_digest=None)
        invalid = recover([bad, old])
        revoked = recover(allowed_refs=refs[:-1])
        other = recover(organization="unrelated", allowed_orgs=[org, "unrelated"])
        partial = recover(restored={})
        if (missing != dict(status="unknown", reason="missing_latest")
                or invalid != dict(status="unknown", reason="no_verified_copy")
                or revoked != dict(status="restricted") or other != revoked
                or partial["status"] != "partial" or target.exists()):
            raise ValueError("unverified backup accepted")
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = recover()
        if (failure != dict(status="unavailable", reason="write_error")
                or target.exists() or before != [p.read_bytes() for p in backups]):
            raise ValueError("write failure changed a source")
        retry = recover()
        reverse = recover(backups[::-1], destination=root / "reversed")
        single = recover([good], destination=root / "single")
        occupied = recover()
        restarted = FlowStore(target).check_retirement_manifest(org, paths, digest=pin, **grants)
        if (retry != dict(status="recovered", digest=pin, duplicateMatches=1)
                or reverse != retry or single != dict(retry, duplicateMatches=0)
                or occupied != dict(status="unavailable", reason="occupied")
                or restarted != prior["restarted"] or before != [p.read_bytes() for p in backups]):
            raise ValueError("failover did not preserve retirement state")
        return dict(origin="synthetic", actual="unverified", trusted=trusted, missing=missing,
                    invalid=invalid, revoked=revoked, other=other, partial=partial, failure=failure,
                    retry=retry, reverse=reverse, single=single, occupied=occupied, restarted=restarted)


class RetirementFailoverTest(unittest.TestCase):
    def test_older_damaged_and_duplicate_copies(self):
        org = "ridge"
        trusted, refs = [], []
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            for letter, ids in (("a", [10, 35]), ("c", [12, 39, 78]), ("f", [44, 61])):
                folder = root / letter
                folder.mkdir()
                scope = _scope(_batch(ids), letter * 64, org)
                trusted.append(_entry(scope, *_prepare(folder, scope)))
                refs.extend(scope["allowed_refs"])
            grants = dict(allowed_orgs=[org], allowed_refs=refs)
            previous = FlowStore(root / "prior").save_retirement_manifest(org, trusted[:-1], **grants)
            saved = FlowStore(root / "latest").save_retirement_manifest(org, trusted, **grants)
        prior = dict(origin="synthetic", trusted=trusted, saved=saved, previousDigest=previous["digest"],
                     restarted=dict(status="complete", batches=["retired"] * 3, unresolved=0, records=[]))
        result = retirement_failover_sample(dict(parallel=dict(pm_ops_audit_retirement_append=prior)))
        self.assertEqual(result["restarted"], prior["restarted"])
        self.assertEqual(result["retry"]["duplicateMatches"], 1)

    def test_missing_source_cannot_be_the_destination(self):
        with TemporaryDirectory(dir=".") as directory:
            target = Path(directory) / "missing"
            scope = _scope(_batch([42, 57]), "f" * 64, "delta")
            def recover(paths):
                return FlowStore(target).failover_retirement_manifest(
                    "delta", paths, {}, latest_digest="a" * 64, allowed_orgs=["delta"],
                    allowed_refs=scope["allowed_refs"])
            self.assertEqual(recover([target]), dict(status="unavailable", reason="alias"))
            self.assertEqual(recover([]), dict(status="unknown", reason="no_verified_copy"))
            self.assertEqual(recover([target] * 65), dict(status="unknown", reason="invalid_candidates"))
            self.assertFalse(target.exists())
