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


def branch_sync_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_branch_reconcile"]
    entries, preview = prior["trusted"], prior["preview"]
    n, org = preview["commonPrefix"], entries[0]["org"]
    if prior["origin"] != "synthetic" or type(n) is not int or not 0 < n < len(entries)-1:
        raise ValueError("expected synthetic branches")
    base, left, right = entries[:n], entries[:n+1], entries[:n] + entries[n+1:]
    pin = lambda rows: _indexed_pin(org, rows)
    final = pin(entries)
    report = dict(commonPrefix=n, leftOnly=[n+1], rightOnly=list(range(n+1, len(entries))), digest=final)
    if (prior["baseDigest"] != pin(base) or prior["leftDigest"] != pin(left)
            or prior["rightDigest"] != pin(right) or prior["restarted"] != _complete(entries)
            or preview != dict(status="compared", **report)
            or prior["retry"] != dict(status="backed_up", **report)):
        raise ValueError("branch proof mismatch")
    refs = [r["auditRef"] for e in entries for r in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        pairs = {}

        def make(name, batch, partition):
            part = root / name
            part.mkdir()
            scope = _scope(batch, partition, org)
            row = _entry(scope, *_prepare(part, scope))
            pairs[row["marker_digest"]] = (part / "backup", part / "replica")
            return row

        for i, row in enumerate(entries):
            if make(str(i), row["batch"], row["partition_digest"]) != row:
                raise ValueError("marker mismatch")
        alternate = make("alt", left[-1]["batch"], "a"*64 if left[-1]["partition_digest"] != "a"*64 else "b"*64)
        fork = base + [alternate]

        def bundle(name, rows):
            index = FlowStore(root / (name + ".index"))
            subset = {e["marker_digest"]: pairs[e["marker_digest"]] for e in rows}
            if (index.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != pin(rows)
                    or index.backup_retirement_manifest(
                        org, subset, root / name, latest_digest=pin(rows), **grants).get("digest") != pin(rows)):
                raise ValueError("source preparation failed")
            return root / name

        a, b = bundle("a", left), bundle("b", right)
        c, d = bundle("fork", fork), bundle("base", base)
        damaged = bundle("damaged", right)
        (damaged / f"{n+1}.marker").write_bytes(b"bad")
        failed = root / "failed"

        def sync(local=a, donor=b, target=failed, tenant=org, **changes):
            args = dict(current_digest=pin(left), donor_digest=pin(right), approved_digest=final, **grants)
            return FlowStore(local).sync_retirement_branch(
                tenant, entries, donor, target, **{**args, **changes})

        def snapshot():
            return {p: p.read_bytes() for src in (a, b, c, d, damaged) for p in src.iterdir()}

        before = snapshot()
        missing = sync(donor=d, donor_digest=pin(base))
        conflict = sync(donor=c, donor_digest=pin(fork))
        broken = sync(donor=damaged)
        revoked = sync(allowed_refs=refs[:-1])
        other = sync(tenant="outside", allowed_orgs=[org, "outside"])
        if (missing != dict(status="partial", reason="missing_entries")
                or conflict != dict(status="conflict", reason="outside_approval")
                or broken["status"] != "partial" or revoked != dict(status="restricted") or other != revoked
                or sync(approved_digest=pin(left)).get("reason") != "approval_mismatch"
                or sync(donor_digest=pin(left)).get("reason") != "digest_mismatch"
                or sync(target=b / "nested").get("reason") != "inside_source"
                or sync(target=a).get("reason") != "occupied" or failed.exists()):
            raise ValueError("unsafe sync")
        publish = FlowStore._publish

        def interrupt(store, raw):
            if store.path.name == f"{len(entries)}.marker":
                raise OSError("delivery interrupted")
            return publish(store, raw)

        paths = set(root.iterdir())
        with patch.object(FlowStore, "_publish", interrupt):
            failure = sync()
        if failure != dict(status="unavailable", reason="write_error") or set(root.iterdir()) != paths:
            raise ValueError("unexpected publication")

        def restore(local, rows, donor, remote, name):
            target = root / name
            read = FlowStore._private_bytes
            seen = set()

            def record(store):
                if store.path.parent.resolve() == donor.resolve():
                    seen.add(store.path.name)
                return read(store)

            with patch.object(FlowStore, "_private_bytes", record):
                retry = sync(local, donor, target, current_digest=pin(rows), donor_digest=pin(remote))
            expected = {"manifest"} | {f"{i}.{ext}" for i in range(n+1, len(remote)+1)
                                       for ext in ("checkpoint", "marker")}
            if seen != expected or retry != dict(status="backed_up", digest=final, transferred=len(remote)-n):
                raise ValueError("unexpected donor selection")
            restarted = FlowStore(target).check_retirement_backup(org, latest_digest=final, **grants)
            repeat = sync(target, root / "offline", current_digest=final)
            if (restarted != _complete(entries) or repeat != dict(status="current", digest=final, transferred=0)
                    or failed.exists() or snapshot() != before):
                raise ValueError("restart replay guard failed")
            return dict(retry=retry, restarted=restarted, repeat=repeat)

        return dict(origin="synthetic", actual="unverified", trusted=entries, digest=final,
                    leftDigest=pin(left), rightDigest=pin(right), baseDigest=pin(base),
                    left=restore(a, left, b, right, "newA"), right=restore(b, right, a, left, "newB"),
                    failure=failure, missing=missing, conflict=conflict, damaged=broken, revoked=revoked, other=other)


class BranchSyncTest(unittest.TestCase):
    def test_asymmetric_holes(self):
        org, rows = "ridge", []
        for i in range(5):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([51+i, 71+i]), str(i+1)*64, org)
                rows.append(_entry(scope, *_prepare(Path(folder), scope)))
        report = dict(commonPrefix=2, leftOnly=[3], rightOnly=[3, 4], digest=_indexed_pin(org, rows))
        prior = dict(origin="synthetic", trusted=rows, restarted=_complete(rows),
                     baseDigest=_indexed_pin(org, rows[:2]), leftDigest=_indexed_pin(org, rows[:3]),
                     rightDigest=_indexed_pin(org, rows[:2]+rows[3:]), preview=dict(status="compared", **report),
                     retry=dict(status="backed_up", **report))
        evidence = dict(parallel=dict(pm_ops_retirement_branch_reconcile=prior))
        result = branch_sync_sample(evidence)
        self.assertEqual([result[k]["retry"]["transferred"] for k in ("left", "right")], [2, 1])
        prior["leftDigest"] = prior["rightDigest"]
        with self.assertRaises(ValueError):
            branch_sync_sample(evidence)
