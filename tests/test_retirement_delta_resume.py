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


def delta_resume_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_delta_compact"]
    entries, count = prior["trusted"], prior["transferred"]
    org = entries[0]["org"]
    base, delta, final = prior["previousDigest"], prior["deltaDigest"], prior["digest"]
    if (prior["origin"] != "synthetic" or type(count) is not int or not 2 <= count < len(entries)
            or prior["restarted"] != _complete(entries)
            or prior["retry"] != dict(status="backed_up", digest=delta)
            or prior["restored"] != dict(status="backed_up", digest=final)
            or [_indexed_pin(org, part) for part in (entries[:-count], entries[-count:], entries)]
            != [base, delta, final]):
        raise ValueError("unverified compact bundle")
    prefix = entries[:len(entries) - count + 1]
    current = _indexed_pin(org, prefix)
    refs = [r["auditRef"] for e in entries for r in e["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    pins = dict(base_digest=base, delta_digest=delta, latest_digest=final)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        pairs = {}
        for i, entry in enumerate(entries):
            part = root / str(i)
            part.mkdir()
            scope = _scope(entry["batch"], entry["partition_digest"], org)
            if _entry(scope, *_prepare(part, scope)) != entry:
                raise ValueError("wrong marker")
            pairs[entry["marker_digest"]] = (part / "backup", part / "replica")

        def bundle(name, group):
            index = FlowStore(root / (name + ".index"))
            path = root / name
            pin = _indexed_pin(org, group)
            subset = {e["marker_digest"]: pairs[e["marker_digest"]] for e in group}
            if (index.save_retirement_manifest(org, group, indexed=True, **grants).get("digest") != pin
                    or index.backup_retirement_manifest(
                        org, subset, path, latest_digest=pin, **grants).get("digest") != pin):
                raise ValueError("unexpected source")
            return path

        old = bundle("old", entries[:-count])
        combined = bundle("combined", entries[-count:])
        middle = bundle("middle", prefix)
        fork = bundle("fork", prefix[::-1])
        damaged = copytree(combined, root / "damaged")
        (damaged / f"{count}.marker").write_bytes(b"invalid")
        failed, target, direct = (root / name for name in ("failed", "new", "direct"))

        def resume(path=middle, pin=current, source=combined, destination=failed, tenant=org, **options):
            return FlowStore(path).resume_retirement_delta(
                tenant, entries, source, destination, current_digest=pin,
                 **{**grants, **pins, **options})

        def snapshot():
            return {p: p.read_bytes() for d in (old, middle, combined, damaged, fork) for p in d.iterdir()}

        before = snapshot()
        missing = resume(source=root / "absent")
        broken = resume(source=damaged)
        other = resume(tenant="away", allowed_orgs=[org, "away"])
        revoked = resume(allowed_refs=refs[1:])
        diverged = resume(fork, _indexed_pin(org, prefix[::-1]))
        if (missing != dict(status="partial", reason="missing_delta")
                or broken != dict(status="partial", reason="damaged_delta")
                or other != dict(status="restricted") or revoked != other
                or diverged != dict(status="conflict", reason="diverged")
                or resume(latest_digest=base).get("reason") != "digest_mismatch"
                or resume(destination=combined / "nested").get("reason") != "inside_source"):
            raise ValueError("unsafe resume")
        if len(entries) - count > 1:
            short = entries[:-count-1]
            if resume(bundle("short", short), _indexed_pin(org, short)).get("reason") != "missing_prefix":
                raise ValueError("prefix gap accepted")

        publish = FlowStore._publish
        hits = []

        def interrupt(store, raw):
            if store.path.name == f"{len(entries)}.marker":
                hits.append(store.path.name)
                raise OSError("last marker failed")
            return publish(store, raw)

        paths = set(root.iterdir())
        with patch.object(FlowStore, "_publish", interrupt):
            failure = resume()
        if (failure != dict(status="unavailable", reason="write_error") or len(hits) != 1
                or failed.exists() or set(root.iterdir()) != paths or snapshot() != before):
            raise ValueError("unsafe write")
        retry = resume(destination=target)
        restored = FlowStore(old).apply_retirement_delta(org, combined, direct, **pins, **grants)
        latest = resume(target, final)
        if (retry != dict(status="backed_up", digest=final, applied=count-1, skipped=1)
                or restored != prior["restored"] or snapshot() != before
                or latest != dict(status="current", digest=final, applied=0) or failed.exists()
                or {p.name: p.read_bytes() for p in direct.iterdir()}
                != {p.name: p.read_bytes() for p in target.iterdir()}):
            raise ValueError("incorrect suffix")
        for path in (middle, combined, old, direct):
            path.rename(root / ("offline-" + path.name))
        restarted = FlowStore(target).check_retirement_backup(org, latest_digest=final, **grants)
        if restarted != _complete(entries):
            raise ValueError("unverified replay guard")
        return dict(origin="synthetic", actual="unverified", trusted=entries, previousDigest=base,
                    currentDigest=current, deltaDigest=delta, digest=final, transferred=count,
                    missing=missing, damaged=broken, other=other, revoked=revoked, diverged=diverged,
                    failure=failure, retry=retry, latest=latest, restored=restored, restarted=restarted)


class DeltaResumeTest(unittest.TestCase):
    def test_overlap_and_gap(self):
        org, items = "upland", []
        for i in range(5):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([51 + i, 61 + i]), str(i + 1) * 64, org)
                items.append(_entry(scope, *_prepare(Path(folder), scope)))
        final, delta = _indexed_pin(org, items), _indexed_pin(org, items[2:])
        prior = dict(origin="synthetic", trusted=items, digest=final, transferred=3,
                     previousDigest=_indexed_pin(org, items[:2]), deltaDigest=delta,
                     retry=dict(status="backed_up", digest=delta), restarted=_complete(items),
                     restored=dict(status="backed_up", digest=final))
        evidence = dict(parallel=dict(pm_ops_retirement_delta_compact=prior))
        result = delta_resume_sample(evidence)
        self.assertEqual(result["retry"]["applied"], 2)
        prior["previousDigest"] = final
        with self.assertRaises(ValueError):
            delta_resume_sample(evidence)
