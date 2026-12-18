from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_rebuild import _pin
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from tests.test_retirement_manifest_downgrade import _complete, _indexed_pin
from jjamtong.tools.evidence_web.flow_store import FlowStore


def retirement_merge_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_manifest_downgrade"]
    entries = prior["trusted"]
    org = entries[0]["org"]
    if (prior["origin"] != "synthetic" or len(entries) < 3
            or prior["restarted"] != _complete(entries)
            or prior["rollback"] != dict(status="rolled_back", digest=_pin(org, entries))):
        raise ValueError("expected verified synthetic rollback")
    refs = [row["auditRef"] for e in entries for row in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        paths = {}
        for i, entry in enumerate(entries):
            d = root / str(i)
            d.mkdir()
            scope = _scope(entry["batch"], entry["partition_digest"], org)
            if _entry(scope, *_prepare(d, scope)) != entry:
                raise ValueError("synthetic marker mismatch")
            restored = FlowStore(d / "backup").restore_audit_retirement(
                d / "missing", d / "replica", d / "restored", **entry, **grants)
            if restored.get("digest") != entry["marker_digest"]:
                raise ValueError("marker restore failed")
            paths[entry["marker_digest"]] = (d / "backup", d / "restored")

        left, right, target = (root / name for name in ("left", "right", "union"))
        legacy, indexed = entries[:-1], [entries[-1], entries[0]]
        a, b = _pin(org, legacy), _indexed_pin(org, indexed)
        if (FlowStore(left).save_retirement_manifest(org, legacy, **grants)["digest"] != a
                or FlowStore(right).save_retirement_manifest(
                    org, indexed, indexed=True, **grants)["digest"] != b):
            raise ValueError("partition pin mismatch")
        originals = [left, right] + [p for pair in paths.values() for p in pair]
        before = [p.read_bytes() for p in originals]
        args = dict(grants, left_latest=a, right_latest=b)

        def merge(destination=target, peer=right, copies=paths, organization=org, **changes):
            return FlowStore(destination).merge_retirement_manifests(
                organization, left, peer, copies, **dict(args, **changes))

        bad = root / "conflict"
        conflicting = [dict(entries[0], checkpoint_digest="0" * 64)]
        FlowStore(bad).save_retirement_manifest(org, conflicting, **grants)
        conflict = merge(peer=bad, right_latest=_pin(org, conflicting))
        incomplete = paths.copy()
        incomplete.pop(entries[-1]["marker_digest"])
        missing = merge(copies=incomplete)
        denied = merge(allowed_refs=refs[:-1])
        other = merge(organization="elsewhere", allowed_orgs=[org, "elsewhere"])
        stale = merge(right_latest=a)
        if (conflict != dict(status="conflict") or missing != dict(
                status="partial", batches=["retired"] * len(legacy) + ["unknown"],
                unresolved=1, records=[]) or denied != dict(status="restricted")
                or other != denied or stale != dict(status="unknown", reason="digest_mismatch")
                or merge(left_latest=b) != stale or merge(right_latest=None) != dict(status="unknown")
                or target.exists()):
            raise ValueError("unsafe rejection")
        occupied = merge(destination=left)
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = merge()
        if (occupied != dict(status="unavailable", reason="occupied")
                or failure != dict(status="unavailable", reason="write_error") or target.exists()
                or before != [p.read_bytes() for p in originals]):
            raise ValueError("failed publication damaged the source")
        retry = merge()
        expected = _indexed_pin(org, entries)
        if retry != dict(status="merged", digest=expected):
            raise ValueError("unexpected merged entries")
        restarted = FlowStore(target).check_retirement_manifest(org, paths, digest=expected, **grants)
        if (restarted != _complete(entries) or before != [p.read_bytes() for p in originals]
                or merge() != occupied):
            raise ValueError("retirement guard or preservation failed")
        return dict(origin="synthetic", actual="unverified", trusted=entries, restarted=restarted,
                    retry=retry, occupied=occupied, failure=failure, denied=denied, other=other,
                    missing=missing, conflict=conflict, stale=stale)


class RetirementManifestMergeTest(unittest.TestCase):
    def test_overlap_and_resume(self):
        org = "sequoia"
        entries = []
        for i, partition in enumerate("fa8"):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([511+i, 622+i, 733+i]), partition * 64, org)
                entries.append(_entry(scope, *_prepare(Path(folder), scope)))
        prior = dict(origin="synthetic", trusted=entries, restarted=_complete(entries),
                     rollback=dict(status="rolled_back", digest=_pin(org, entries)))
        result = retirement_merge_sample(dict(parallel=dict(pm_ops_retirement_manifest_downgrade=prior)))
        self.assertEqual(result["restarted"]["batches"], ["retired"] * 3)
        self.assertEqual(result["retry"]["digest"], _indexed_pin(org, entries))
