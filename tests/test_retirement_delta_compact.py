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


def delta_compact_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_delta_repair"]
    entries = prior["trusted"]
    org = entries[0]["org"]
    n, m = prior["transferred"]
    base, middle, final = prior["previousDigest"], prior["intermediateDigest"], prior["digest"]
    first, second = prior["deltaDigests"]
    if (prior["origin"] != "synthetic" or prior["restarted"] != _complete(entries)
            or prior["retry"] != dict(status="backed_up", digest=final)
            or not all(type(k) is int and k > 0 for k in (n, m)) or n + m >= len(entries)):
        raise ValueError("unverified repair")
    groups = [entries[:-n-m], entries[-n-m:-m], entries[-m:]]
    if ([_indexed_pin(org, group) for group in groups] != [base, first, second]
            or middle != _indexed_pin(org, entries[:-m]) or final != _indexed_pin(org, entries)):
        raise ValueError("unverified pins")
    combined = _indexed_pin(org, entries[-n-m:])
    refs = [r["auditRef"] for e in entries for r in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        old, left, right, bad, failed, target = (
            root / name for name in ("old", "left", "right", "broken", "failed", "new"))
        for group, path, digest in zip(groups, (old, left, right), (base, first, second)):
            with TemporaryDirectory(dir=root) as scratch:
                pairs = {}
                for i, entry in enumerate(group):
                    part = Path(scratch) / str(i)
                    part.mkdir()
                    scope = _scope(entry["batch"], entry["partition_digest"], org)
                    if _entry(scope, *_prepare(part, scope)) != entry:
                        raise ValueError("wrong marker")
                    pairs[entry["marker_digest"]] = (part / "backup", part / "replica")
                index = FlowStore(Path(scratch) / "index")
                if (index.save_retirement_manifest(org, group, indexed=True, **grants).get("digest") != digest
                        or index.backup_retirement_manifest(
                            org, pairs, path, latest_digest=digest, **grants).get("digest") != digest):
                    raise ValueError("unexpected source")

        chain = [(left, n, first, middle), (right, m, second, final)]
        pins = dict(base_digest=base, latest_digest=final)

        def compact(steps=chain, destination=failed, organization=org, **options):
            return FlowStore(old).compact_retirement_delta_chain(
                organization, entries, steps, destination, **pins, **dict(grants, **options))

        def snapshot():
            return {p: p.read_bytes() for d in (old, left, right, bad) for p in d.iterdir()}

        copytree(right, bad)
        (bad / "1.marker").write_bytes(b"invalid")
        before = snapshot()
        missing = compact(chain[:1])
        reverse = compact(chain[::-1])
        damaged = compact([chain[0], (bad, m, second, final)])
        other = compact(organization="away", allowed_orgs=[org, "away"])
        revoked = compact(allowed_refs=refs[:-1])
        if (missing != dict(status="unknown", reason="digest_mismatch") or reverse != missing
                or damaged != dict(status="partial", steps=["verified", "damaged"])
                or revoked != dict(status="restricted") or other != revoked
                or compact(destination=left / "nested").get("reason") != "inside_source"
                or compact(destination=old).get("reason") != "occupied"):
            raise ValueError("invalid compaction accepted")
        publish = FlowStore._publish
        hits = []

        def interrupt(store, raw):
            if store.path.name == f"{n+m}.checkpoint":
                hits.append(store.path.name)
                raise OSError("last checkpoint failed")
            return publish(store, raw)

        with patch.object(FlowStore, "_publish", interrupt):
            failure = compact()
        if (failure != dict(status="unavailable", reason="write_error") or len(hits) != 1
                or set(root.iterdir()) != {old, left, right, bad} or snapshot() != before):
            raise ValueError("unsafe failure")
        retry = compact(destination=target)
        sequential = FlowStore(old).apply_retirement_delta_chain(
            org, [(left, first, middle), (right, second, final)], root / "sequence", **pins, **grants)
        if (retry != dict(status="backed_up", digest=combined) or sequential != prior["retry"]
                or snapshot() != before):
            raise ValueError("incorrect suffix")
        for path in (left, right, bad, root / "sequence"):
            path.rename(root / ("offline-" + path.name))
        restored = FlowStore(old).apply_retirement_delta(
            org, target, root / "final", delta_digest=combined, **pins, **grants)
        for path in (old, target):
            path.rename(root / ("offline-" + path.name))
        restarted = FlowStore(root / "final").check_retirement_backup(
            org, latest_digest=final, **grants)
        if restored != sequential or restarted != _complete(entries):
            raise ValueError("unverified restore")
        return dict(origin="synthetic", actual="unverified", trusted=entries, previousDigest=base,
                    digest=final, transferred=n+m, deltaDigest=combined, missing=missing, reverse=reverse,
                    damaged=damaged, other=other, revoked=revoked, failure=failure, retry=retry,
                    sequential=sequential, restored=restored, restarted=restarted)


class DeltaCompactTest(unittest.TestCase):
    def test_unequal_generations(self):
        org, items = "seaside", []
        for i in range(4):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([31 + i, 41 + i]), str(i + 1) * 64, org)
                items.append(_entry(scope, *_prepare(Path(folder), scope)))
        final = _indexed_pin(org, items)
        prior = dict(origin="synthetic", trusted=items, digest=final, transferred=[2, 1],
                     previousDigest=_indexed_pin(org, items[:1]), intermediateDigest=_indexed_pin(org, items[:3]),
                     deltaDigests=[_indexed_pin(org, items[1:3]), _indexed_pin(org, items[3:])],
                     retry=dict(status="backed_up", digest=final), restarted=_complete(items))
        evidence = dict(parallel=dict(pm_ops_retirement_delta_repair=prior))
        result = delta_compact_sample(evidence)
        self.assertEqual(result["deltaDigest"], _indexed_pin(org, items[1:]))
        prior["intermediateDigest"] = final
        with self.assertRaises(ValueError):
            delta_compact_sample(evidence)
