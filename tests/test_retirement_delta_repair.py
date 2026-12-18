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


def delta_repair_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_delta_chain"]
    entries = prior["trusted"]
    org = entries[0]["org"]
    n, m = prior["transferred"]
    base, middle, final = prior["previousDigest"], prior["intermediateDigest"], prior["digest"]
    first, second = prior["deltaDigests"]
    groups = [entries[:-n-m], entries[-n-m:-m], entries[-m:]]
    if (prior["origin"] != "synthetic" or prior["restarted"] != _complete(entries)
            or prior["retry"] != dict(status="backed_up", digest=final)
            or not all(type(k) is int and k > 0 for k in (n, m)) or n + m >= len(entries)
            or [_indexed_pin(org, group) for group in groups] != [base, first, second]
            or middle != _indexed_pin(org, entries[:-m]) or final != _indexed_pin(org, entries)):
        raise ValueError("unverified chain")
    refs = [r["auditRef"] for e in entries for r in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        old, left, right, bad, failed, target = (
            root / name for name in ("old", "replacement", "retained", "broken", "failed", "new"))
        for group, path, digest in zip(groups, (old, left, right), (base, first, second)):
            with TemporaryDirectory(dir=root) as scratch:
                pairs = {}
                for i, e in enumerate(group):
                    part = Path(scratch) / str(i)
                    part.mkdir()
                    scope = _scope(e["batch"], e["partition_digest"], org)
                    if _entry(scope, *_prepare(part, scope)) != e:
                        raise ValueError("wrong marker")
                    pairs[e["marker_digest"]] = (part / "backup", part / "replica")
                index = FlowStore(Path(scratch) / "index")
                if (index.save_retirement_manifest(org, group, indexed=True, **grants).get("digest") != digest
                        or index.backup_retirement_manifest(
                            org, pairs, path, latest_digest=digest, **grants).get("digest") != digest):
                    raise ValueError("unexpected source")

        def repair(one=left, two=right, pin=first, destination=failed, organization=org, **options):
            chain = [(one, n, pin, middle), (two, m, second, final)]
            return FlowStore(old).repair_retirement_delta_chain(
                organization, entries, chain, destination, base_digest=base, latest_digest=final,
                **dict(grants, **options))

        def snapshot():
            return {p: p.read_bytes() for d in (old, left, right, bad) for p in d.iterdir()}

        missing = repair(bad)
        copytree(left, bad)
        (bad / "1.marker").write_bytes(b"damaged")
        before = snapshot()
        damaged = repair(bad)
        tail = repair(two=bad)
        revoked = repair(bad, allowed_refs=refs[:-1])
        other = repair(bad, organization="away", allowed_orgs=[org, "away"])
        mismatch = repair(pin=final)
        if (missing != dict(status="partial", steps=["missing", "deferred"])
                or damaged != dict(status="partial", steps=["damaged", "deferred"])
                or tail != dict(status="partial", steps=["verified", "damaged"])
                or other != dict(status="restricted") or revoked != other
                or mismatch != dict(status="unknown", reason="digest_mismatch") or failed.exists()):
            raise ValueError("incorrect repair plan")

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = repair()
        if (failure != dict(status="unavailable", reason="write_error") or snapshot() != before
                or set(root.iterdir()) != {old, left, right, bad}):
            raise ValueError("unsafe failure")
        retry = repair(destination=target)
        if retry != prior["retry"] or snapshot() != before:
            raise ValueError("unexpected repair result")
        for path in (old, left, right, bad):
            path.rename(root / ("offline-" + path.name))
        restarted = FlowStore(target).check_retirement_backup(org, latest_digest=final, **grants)
        if restarted != _complete(entries):
            raise ValueError("incomplete replay protection")
        return dict(origin="synthetic", actual="unverified", trusted=entries, digest=final,
                    previousDigest=base, intermediateDigest=middle, deltaDigests=[first, second],
                    transferred=[n, m], missing=missing, damaged=damaged, tail=tail, revoked=revoked,
                    other=other, mismatch=mismatch, failure=failure, retry=retry, restarted=restarted)


class DeltaRepairTest(unittest.TestCase):
    def test_unequal_generations(self):
        org, items = "forest", []
        for i in range(4):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([11 + i, 21 + i]), str(i + 1) * 64, org)
                items.append(_entry(scope, *_prepare(Path(folder), scope)))
        final = _indexed_pin(org, items)
        prior = dict(origin="synthetic", trusted=items, digest=final, transferred=[1, 2],
                     previousDigest=_indexed_pin(org, items[:1]), intermediateDigest=_indexed_pin(org, items[:2]),
                     deltaDigests=[_indexed_pin(org, items[1:2]), _indexed_pin(org, items[2:])],
                     retry=dict(status="backed_up", digest=final), restarted=_complete(items))
        evidence = dict(parallel=dict(pm_ops_retirement_delta_chain=prior))
        result = delta_repair_sample(evidence)
        self.assertEqual(result["restarted"], _complete(items))
        prior["deltaDigests"].reverse()
        with self.assertRaises(ValueError):
            delta_repair_sample(evidence)
