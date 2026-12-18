from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def retirement_manifest_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_retirement_inventory"]
    trusted = prior["trusted"]
    if prior["origin"] != "synthetic" or len(trusted) != 2:
        raise ValueError("expected two synthetic retirements")
    org = trusted[0]["org"]
    refs = [r["auditRef"] for entry in trusted for r in entry["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        paths = {}
        for i, entry in enumerate(trusted):
            source = root / str(i)
            source.mkdir()
            scope = _scope(entry["batch"], entry["partition_digest"], org)
            if _entry(scope, *_prepare(source, scope)) != entry:
                raise ValueError("retirement pins changed")
            paths[entry["marker_digest"]] = [source / "backup", source / "replica"]

        replica, short, target = (root / name for name in ("replica", "short", "target"))
        saved = FlowStore(replica).save_retirement_manifest(org, trusted, **grants)
        digest = saved["digest"]
        single = FlowStore(short).save_retirement_manifest(org, trusted[:1], **grants)
        subset = {trusted[0]["marker_digest"]: paths[trusted[0]["marker_digest"]]}

        def check(path, copies=paths, **changes):
            args = dict(grants, digest=digest)
            return FlowStore(path).check_retirement_manifest(org, copies, **dict(args, **changes))

        if check(short, subset, digest=single["digest"])["status"] != "complete":
            raise ValueError("invalid subset control")
        truncated = check(short, subset, destination=target)
        before = replica.read_bytes()
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = check(replica, destination=target)
        if (truncated != dict(status="unknown", reason="digest_mismatch")
                or failure != dict(status="unavailable", reason="write_error")
                or target.exists() or before != replica.read_bytes()):
            raise ValueError("unverified copy or failed preservation")
        revoked = check(replica, allowed_refs=refs[:-1], destination=target)
        if revoked != dict(status="restricted") or target.exists():
            raise ValueError("revoked copy")
        retry = check(replica, destination=target)
        restarted = check(target)
        if (retry != dict(status="recovered", digest=digest) or restarted != prior["restarted"]
                or restarted != dict(status="complete", batches=["retired"]*2, unresolved=0, records=[])):
            raise ValueError("manifest restart mismatch")
        return dict(origin="synthetic", actual="unverified", saved=saved, truncated=truncated,
                    failure=failure, revoked=revoked, retry=retry, restarted=restarted)


class RetirementManifestTest(unittest.TestCase):
    def test_pinned_subset_replica_and_restart(self):
        trusted = []
        for key, nums in (("b", [21, 24, 25]), ("c", [81, 88])):
            scope = _scope(_batch(nums), key*64, "south")
            with TemporaryDirectory(dir=".") as directory:
                trusted.append(_entry(scope, *_prepare(Path(directory), scope)))
        prior = dict(origin="synthetic", trusted=trusted, restarted=dict(
            status="complete", batches=["retired"]*2, unresolved=0, records=[]))
        result = retirement_manifest_sample(dict(parallel=dict(pm_ops_audit_retirement_inventory=prior)))
        self.assertEqual(result["restarted"]["unresolved"], 0)

    def test_fresh_authority_version_and_missing_evidence(self):
        scope = _scope(_batch([37, 45]), "e"*64, "coast")
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            entry = _entry(scope, *_prepare(root, scope))
            path = root / "copy"
            store = FlowStore(path)
            grants = dict(allowed_refs=scope["allowed_refs"], allowed_orgs=["coast", "other"])
            pin = store.save_retirement_manifest("coast", [entry], **grants)["digest"]

            def inspect(org="coast", **changes):
                return store.check_retirement_manifest(org, {}, **dict(dict(grants, digest=pin), **changes))

            self.assertEqual(inspect(), dict(status="partial", batches=["unknown"], unresolved=1, records=[]))
            self.assertEqual(inspect(digest=None), dict(status="unknown"))
            self.assertEqual(inspect("other"), dict(status="restricted"))
            self.assertEqual(inspect(allowed_orgs=[]), dict(status="restricted"))
            self.assertEqual(inspect(allowed_refs=[]), dict(status="restricted"))
            before = path.read_bytes()
            self.assertEqual(inspect(destination=path), dict(status="unavailable", reason="occupied"))
            self.assertEqual(path.read_bytes(), before)
            future = before.replace(b"manifest.v1", b"manifest.v2")
            path.write_bytes(future)
            self.assertEqual(inspect(digest=sha256(future).hexdigest()), dict(status="unsupported"))
