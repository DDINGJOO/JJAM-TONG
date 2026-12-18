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


def retirement_repair_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_manifest_merge"]
    entries = prior["trusted"]
    org = entries[0]["org"]
    pin = _indexed_pin(org, entries)
    if (prior["origin"] != "synthetic" or len(entries) < 3
            or prior["restarted"] != _complete(entries)
            or prior["retry"] != dict(status="merged", digest=pin)):
        raise ValueError("expected a verified synthetic merge")
    refs = [r["auditRef"] for entry in entries for r in entry["batch"]["records"]]
    grants = dict(allowed_orgs=[org], allowed_refs=refs)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        manifest = root / "merged"
        if FlowStore(manifest).save_retirement_manifest(
                org, entries, indexed=True, **grants).get("digest") != pin:
            raise ValueError("merged pin mismatch")
        paths, replicas, originals = {}, [], [manifest]
        end = len(entries)
        for i, entry in enumerate(entries, 1):
            d = root / str(i)
            d.mkdir()
            scope = _scope(entry["batch"], entry["partition_digest"], org)
            if _entry(scope, *_prepare(d, scope)) != entry:
                raise ValueError("synthetic entry mismatch")
            replicas.append(d / "replica")
            originals.extend([d / "backup", d / "replica"])
            marker = d / "marker" if i in (1, end) else d / "replica"
            paths[entry["marker_digest"]] = (d / "backup", marker)
        before = [p.read_bytes() for p in originals]
        first, last = [paths[e["marker_digest"]][1] for e in (entries[0], entries[-1])]

        def repair(position=None, replica=None, organization=org, **options):
            return FlowStore(manifest).repair_retirement_manifest(
                organization, paths, position=position, replica=replica,
                **{**grants, "latest_digest": pin, **options})

        initial = repair()
        stale = repair(1, replicas[0], latest_digest="0" * 64)
        denied = repair(1, replicas[0], allowed_refs=refs[:-1])
        other = repair(1, replicas[0], organization="away", allowed_orgs=["away", org])
        mismatch = repair(1, replicas[-1])
        if (initial.get("positions") != [1, end] or initial["status"] != "partial"
                or stale != dict(status="unknown", reason="digest_mismatch")
                or denied != dict(status="restricted") or other != denied
                or mismatch != dict(status="unknown")
                or any(repair(i, replicas[0]) != mismatch for i in (True, 0, -1, 2, end + 1))
                or first.exists() or last.exists()):
            raise ValueError("unexpected disclosure or publication")
        first.write_bytes(b"occupied")
        first.chmod(0o600)
        occupied = repair(1, replicas[0])
        if occupied != dict(status="unavailable", reason="occupied") or first.read_bytes() != b"occupied":
            raise ValueError("occupied marker replaced")
        first.unlink()
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = repair(1, replicas[0])
        if (failure != dict(status="unavailable", reason="write_error") or first.exists()
                or before != [p.read_bytes() for p in originals]):
            raise ValueError("failed repair damaged originals")
        retry = repair(1, replicas[0])
        if (retry != repair() or retry["status"] != "partial" or retry["positions"] != [end]
                or last.exists() or first.read_bytes() != replicas[0].read_bytes()):
            raise ValueError("unexpected partial recovery")
        final = repair(end, replicas[-1])
        restarted = FlowStore(manifest).check_retirement_manifest(org, paths, digest=pin, **grants)
        if (final != dict(_complete(entries), positions=[]) or restarted != _complete(entries)
                or first.read_bytes() != replicas[0].read_bytes()
                or before != [p.read_bytes() for p in originals]):
            raise ValueError("replay guard or source preservation failed")
        return dict(origin="synthetic", actual="unverified", trusted=entries, digest=pin,
                    initial=initial, retry=retry, final=final, restarted=restarted, stale=stale,
                    denied=denied, other=other, mismatch=mismatch, occupied=occupied, failure=failure)


class RetirementManifestRepairTest(unittest.TestCase):
    def test_selective_restore(self):
        entries = []
        org = "grove"
        for i, partition in enumerate("a91"):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([430+i, 520+i, 655+i]), partition * 64, org)
                entries.append(_entry(scope, *_prepare(Path(folder), scope)))
        prior = dict(origin="synthetic", trusted=entries, restarted=_complete(entries),
                     retry=dict(status="merged", digest=_indexed_pin(org, entries)))
        result = retirement_repair_sample(dict(parallel=dict(pm_ops_retirement_manifest_merge=prior)))
        self.assertEqual(result["initial"]["positions"], [1, 3])
        self.assertEqual(result["retry"]["positions"], [3])
        self.assertEqual(result["restarted"]["batches"], ["retired"] * 3)
