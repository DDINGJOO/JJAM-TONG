from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def retirement_append_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_retirement_manifest"]
    trusted = prior["trusted"]
    if (prior["origin"] != "synthetic" or not trusted or prior["restarted"] != dict(
            status="complete", batches=["retired"]*len(trusted), unresolved=0, records=[])):
        raise ValueError("unverified manifest")
    org = trusted[0]["org"]
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        paths = {}

        def materialize(scope):
            folder = root / str(len(paths))
            folder.mkdir()
            entry = _entry(scope, *_prepare(folder, scope))
            paths[entry["marker_digest"]] = (folder / "backup", folder / "replica")
            return entry

        for item in trusted:
            if materialize(_scope(item["batch"], item["partition_digest"], org)) != item:
                raise ValueError("retirement mismatch")
        extra = materialize(_scope(_batch([513027, 513028]), "a"*64, org))
        expanded = trusted + [extra]
        refs = [row["auditRef"] for item in expanded for row in item["batch"]["records"]]
        grants = dict(allowed_orgs=[org], allowed_refs=refs)
        old, target = root / "previous", root / "next"
        store = FlowStore(old)
        if store.save_retirement_manifest(org, trusted, **grants) != prior["saved"]:
            raise ValueError("previous digest mismatch")
        before = old.read_bytes()
        pin = prior["saved"]["digest"]

        def append(entry=extra, **changes):
            args = dict(grants, previous_digest=pin, latest_digest=pin)
            return store.append_retirement_manifest(org, entry, paths, target,
                                                     **dict(args, **changes))

        revoked = append(allowed_refs=refs[:-1])
        other = append(dict(extra, org=org + "-other"))
        missing = append(latest_digest=None)
        conflict = append(dict(trusted[0], partition_digest="0"*64))
        if (other != dict(status="restricted") or revoked != other
                or missing != dict(status="unknown", reason="missing_latest")
                or conflict != dict(status="conflict") or target.exists()):
            raise ValueError("invalid generation accepted")
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = append()
        if (failure != dict(status="unavailable", reason="write_error")
                or old.read_bytes() != before or target.exists()):
            raise ValueError("failed write changed state")
        saved = append()
        latest = saved["digest"]
        duplicate = append()
        stale = append(latest_digest=latest)
        rollback = FlowStore(old).check_retirement_manifest(org, paths, digest=latest, **grants)
        restarted = FlowStore(target).check_retirement_manifest(org, paths, digest=latest, **grants)
        if (saved["status"] != "saved" or old.read_bytes() != before or pin == latest
                or duplicate != dict(status="duplicate", digest=latest)
                or stale != dict(status="unknown", reason="stale_generation")
                or rollback != dict(status="unknown", reason="digest_mismatch")
                or restarted != dict(status="complete", batches=["retired"]*len(expanded),
                                     unresolved=0, records=[])):
            raise ValueError("recovery mismatch")
        return dict(origin="synthetic", actual="unverified", previousDigest=pin, saved=saved,
                    duplicate=duplicate, stale=stale, rollback=rollback, failure=failure,
                    revoked=revoked, other=other, missing=missing, conflict=conflict,
                    restarted=restarted, trusted=expanded)


class RetirementAppendTest(unittest.TestCase):
    def test_restart_and_rollback(self):
        scope = _scope(_batch([98, 102, 501]), "b"*64, "north")
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            entry = _entry(scope, *_prepare(root, scope))
            saved = FlowStore(root / "one").save_retirement_manifest(
                "north", [entry], allowed_orgs=["north"], allowed_refs=scope["allowed_refs"])
        prior = dict(origin="synthetic", saved=saved, trusted=[entry], restarted=dict(
            status="complete", batches=["retired"], unresolved=0, records=[]))
        result = retirement_append_sample(dict(parallel=dict(pm_ops_audit_retirement_manifest=prior)))
        self.assertEqual(result["restarted"]["batches"], ["retired", "retired"])

    def test_fresh_authority_and_duplicate_after_commit(self):
        scope = _scope(_batch([20, 41]), "c"*64, "east")
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            entry = _entry(scope, *_prepare(root, scope))
            store = FlowStore(root / "base")
            grants = dict(allowed_orgs=["east", "west"], allowed_refs=scope["allowed_refs"])
            pin = store.save_retirement_manifest("east", [entry], **grants)["digest"]
            paths = {entry["marker_digest"]: [root / "backup", root / "replica"]}

            def append(org="east", copies=paths, **changes):
                args = dict(grants, previous_digest=pin, latest_digest=pin)
                return store.append_retirement_manifest(org, entry, copies, root / "new",
                                                        **dict(args, **changes))

            self.assertEqual(append(), dict(status="duplicate", digest=pin))
            self.assertEqual(append("west"), dict(status="restricted"))
            self.assertEqual(append(allowed_refs=[]), dict(status="restricted"))
            self.assertEqual(append(previous_digest="a"*64),
                             dict(status="unknown", reason="digest_mismatch"))
            self.assertEqual(append(copies={}), dict(status="partial", batches=["unknown"],
                                                     unresolved=1, records=[]))
            self.assertFalse((root / "new").exists())
