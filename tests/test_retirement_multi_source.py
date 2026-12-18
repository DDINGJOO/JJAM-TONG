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


def multi_source_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_branch_sync"]
    rows = prior["trusted"]
    org = rows[0]["org"]
    final = _indexed_pin(org, rows)
    if (prior["origin"] != "synthetic" or len(rows) < 3 or prior["digest"] != final
            or any(prior[k]["restarted"] != _complete(rows) for k in ("left", "right"))):
        raise ValueError("expected verified synthetic inventory")
    refs = [r["auditRef"] for row in rows for r in row["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        pairs = {}

        def make(batch, partition):
            path = root / str(len(pairs))
            path.mkdir()
            scope = _scope(batch, partition, org)
            entry = _entry(scope, *_prepare(path, scope))
            pairs[entry["marker_digest"]] = path / "backup", path / "replica"
            return entry

        for row in rows:
            if make(row["batch"], row["partition_digest"]) != row:
                raise ValueError("invalid marker")
        alt = make(rows[0]["batch"], "f"*64 if rows[0]["partition_digest"] != "f"*64 else "e"*64)

        def bundle(name, entries):
            index = FlowStore(root / (name + ".index"))
            pin = _indexed_pin(org, entries)
            subset = {e["marker_digest"]: pairs[e["marker_digest"]] for e in entries}
            if (index.save_retirement_manifest(org, entries, indexed=True, **grants).get("digest") != pin
                    or index.backup_retirement_manifest(
                        org, subset, root / name, latest_digest=pin, **grants).get("digest") != pin):
                raise ValueError("bundle failed")
            return root / name, pin

        local, first = bundle("local", rows[:-2])
        second = bundle("second", [rows[-2], rows[0]])
        third = bundle("third", [rows[0], rows[-1], rows[-2]])
        outside = bundle("outside", [alt])
        damaged = bundle("damaged", [rows[-1]])
        (damaged[0] / "1.marker").write_bytes(b"bad")
        failed, target = root / "failed", root / "restored"

        def snapshot():
            return {p: p.read_bytes() for p in root.glob("*/*") if p.parent != target}

        def sync(donors, destination=failed, tenant=org, **changes):
            args = dict(current_digest=first, approved_digest=final, **grants)
            return FlowStore(local).sync_retirement_sources(
                tenant, rows, donors, destination, **{**args, **changes})

        before = snapshot()
        donors = [second, third]
        missing = sync([second])
        conflict = sync([second, outside])
        broken = sync([second, damaged])
        revoked = sync([second], allowed_refs=refs[:-1])
        other = sync(donors, tenant="other-org", allowed_orgs=[org, "other-org"])
        if (missing != dict(status="partial", reason="missing_entries", missingPositions=[len(rows)])
                or conflict != dict(status="conflict", reason="outside_approval")
                or broken["status"] != "partial" or revoked != dict(status="restricted") or other != revoked
                or sync(donors, approved_digest=first).get("reason") != "approval_mismatch"
                or sync([second, (third[0], first)]).get("reason") != "digest_mismatch"
                or sync([second, second]).get("reason") != "alias"
                or sync(donors, third[0] / "child").get("reason") != "inside_source" or failed.exists()):
            raise ValueError("unsafe selection")

        publish = FlowStore._publish

        def interrupt(store, raw):
            if store.path.name == f"{len(rows)}.marker":
                raise OSError("interrupted")
            return publish(store, raw)

        paths = set(root.iterdir())
        with patch.object(FlowStore, "_publish", interrupt):
            failure = sync(donors)
        if failure != dict(status="unavailable", reason="write_error") or paths != set(root.iterdir()):
            raise ValueError("partial publication")
        read = FlowStore._private_bytes
        seen = set()

        def record(store):
            if store.path.parent.resolve() == third[0].resolve():
                seen.add(store.path.name)
            return read(store)

        with patch.object(FlowStore, "_private_bytes", record):
            retry = sync(donors, target)
        restarted = FlowStore(target).check_retirement_backup(org, latest_digest=final, **grants)
        repeat = FlowStore(target).sync_retirement_sources(
            org, rows, [(root / "offline", first)], failed, current_digest=final, approved_digest=final, **grants)
        if (seen != {"manifest", "2.checkpoint", "2.marker"} or restarted != _complete(rows)
                or retry != dict(status="backed_up", digest=final, transferred=2)
                or repeat != dict(status="current", digest=final, transferred=0)
                or failed.exists() or before != snapshot()):
            raise ValueError("unexpected restore or replay")
        return dict(origin="synthetic", actual="unverified", trusted=rows, digest=final,
                    sourceDigests=[first, second[1], third[1]], missing=missing, failure=failure,
                    retry=retry, restarted=restarted, repeat=repeat, damaged=broken,
                    conflict=conflict, revoked=revoked, other=other)


class MultiSourceTest(unittest.TestCase):
    def test_reordered_overlaps(self):
        rows = []
        for i in range(4):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([21+i, 61+i]), str(i+1)*64, "harbor")
                rows.append(_entry(scope, *_prepare(Path(folder), scope)))
        prior = dict(origin="synthetic", trusted=rows, digest=_indexed_pin("harbor", rows),
                     left=dict(restarted=_complete(rows)), right=dict(restarted=_complete(rows)))
        evidence = dict(parallel=dict(pm_ops_retirement_branch_sync=prior))
        result = multi_source_sample(evidence)
        self.assertEqual(result["missing"]["missingPositions"], [4])
        self.assertEqual(result["retry"]["transferred"], 2)
        prior["digest"] = _indexed_pin("harbor", rows[::-1])
        with self.assertRaises(ValueError):
            multi_source_sample(evidence)
