from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from tests.test_retirement_manifest_downgrade import _complete, _indexed_pin
from jjamtong.tools.evidence_web.flow_store import FlowStore


def branch_reconcile_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_delta_resume"]
    entries, count = prior["trusted"], prior["transferred"]
    org = entries[0]["org"]
    if prior["origin"] != "synthetic" or type(count) is not int or not 2 <= count < len(entries):
        raise ValueError("expected synthetic branches")
    base = entries[:-count]
    left = base + [entries[len(base)]]
    right = base + entries[len(left):]
    pin = lambda group: _indexed_pin(org, group)
    final = pin(entries)
    if (prior["restarted"] != _complete(entries) or prior["digest"] != final
            or prior["previousDigest"] != pin(base) or prior["currentDigest"] != pin(left)
            or prior["deltaDigest"] != pin(entries[-count:])
            or prior["retry"] != dict(status="backed_up", digest=final, applied=count-1, skipped=1)):
        raise ValueError("unverified resumed bundle")
    refs = [r["auditRef"] for e in entries for r in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        pairs = {}

        def make(name, batch, partition):
            part = root / name
            part.mkdir()
            scope = _scope(batch, partition, org)
            entry = _entry(scope, *_prepare(part, scope))
            pairs[entry["marker_digest"]] = (part / "backup", part / "replica")
            return entry

        for i, entry in enumerate(entries):
            if make(str(i), entry["batch"], entry["partition_digest"]) != entry:
                raise ValueError("unexpected marker")
        alt = make("alternate", left[-1]["batch"], "a"*64 if left[-1]["partition_digest"] != "a"*64 else "b"*64)

        def bundle(name, rows):
            index = FlowStore(root / (name + ".index"))
            subset = {e["marker_digest"]: pairs[e["marker_digest"]] for e in rows}
            if (index.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != pin(rows)
                    or index.backup_retirement_manifest(
                        org, subset, root / name, latest_digest=pin(rows), **grants).get("digest") != pin(rows)):
                raise ValueError("unexpected source")
            return root / name

        a, b, fork = bundle("left", left), bundle("right", right), bundle("fork", base + [alt])
        damaged = copytree(b, root / "damaged")
        (damaged / f"{len(right)}.marker").write_bytes(b"invalid")
        failed, new = root / "failed", root / "new"

        def reconcile(source=b, target=failed, tenant=org, **changes):
            args = dict(base_count=len(base), base_digest=pin(base), left_digest=pin(left),
                        right_digest=pin(right), approved_digest=final, **grants)
            return FlowStore(a).reconcile_retirement_branches(
                tenant, source, destination=target, **{**args, **changes})

        def snapshot():
            return {p: p.read_bytes() for d in (a, b, damaged, fork) for p in d.iterdir()}

        before = snapshot()
        preview = reconcile(target=None, approved_digest=None)
        expected = dict(commonPrefix=len(base), leftOnly=[len(left)],
                        rightOnly=list(range(len(base)+1, len(right)+1)), digest=final)
        conflict = reconcile(fork, right_digest=pin(base + [alt]))
        missing = reconcile(root / "absent")
        broken = reconcile(damaged)
        revoked = reconcile(allowed_refs=refs[:-1])
        other = reconcile(tenant="remote", allowed_orgs=[org, "remote"])
        if (preview != dict(status="compared", **expected)
                or conflict != dict(status="conflict", reason="overlapping_reference")
                or missing != dict(status="partial", reason="missing_branch")
                or broken != dict(status="partial", reason="damaged_branch")
                or revoked != dict(status="restricted") or other != revoked
                or reconcile(base_digest=final).get("reason") != "different_base"
                or reconcile(approved_digest=pin(left)).get("reason") != "approval_mismatch"
                or reconcile(target=b / "nested").get("reason") != "inside_source"
                or reconcile(target=a).get("reason") != "occupied" or failed.exists()):
            raise ValueError("unsafe branch selection")

        publish = FlowStore._publish

        def interrupt(store, raw):
            if store.path.name == f"{len(entries)}.marker":
                raise OSError("last marker failed")
            return publish(store, raw)

        paths = set(root.iterdir())
        with patch.object(FlowStore, "_publish", interrupt):
            failure = reconcile()
        if (failure != dict(status="unavailable", reason="write_error")
                or paths != set(root.iterdir()) or snapshot() != before):
            raise ValueError("partial publication")
        retry = reconcile(target=new)
        if retry != dict(status="backed_up", **expected) or snapshot() != before:
            raise ValueError("incorrect union")
        for path in (a, b):
            path.rename(root / ("offline-" + path.name))
        restarted = FlowStore(new).check_retirement_backup(org, latest_digest=final, **grants)
        if restarted != _complete(entries):
            raise ValueError("replay guard missing")
        return dict(origin="synthetic", actual="unverified", trusted=entries, baseDigest=pin(base),
                    leftDigest=pin(left), rightDigest=pin(right), preview=preview, conflict=conflict,
                    missing=missing, damaged=broken, other=other, revoked=revoked, failure=failure,
                    retry=retry, restarted=restarted)


class BranchReconcileTest(unittest.TestCase):
    def test_asymmetric_branches(self):
        org, items = "forest", []
        for i in range(5):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([21 + i, 31 + i]), str(i + 1)*64, org)
                items.append(_entry(scope, *_prepare(Path(folder), scope)))
        digest = _indexed_pin(org, items)
        prior = dict(origin="synthetic", trusted=items, digest=digest, transferred=3,
                     previousDigest=_indexed_pin(org, items[:2]), currentDigest=_indexed_pin(org, items[:3]),
                     deltaDigest=_indexed_pin(org, items[2:]), restarted=_complete(items),
                     retry=dict(status="backed_up", digest=digest, applied=2, skipped=1))
        evidence = dict(parallel=dict(pm_ops_retirement_delta_resume=prior))
        self.assertEqual(branch_reconcile_sample(evidence)["preview"]["rightOnly"], [3, 4])
        prior["currentDigest"] = digest
        with self.assertRaises(ValueError):
            branch_reconcile_sample(evidence)
