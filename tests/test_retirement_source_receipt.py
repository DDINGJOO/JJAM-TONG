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


def source_receipt_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_multi_source"]
    rows = prior["trusted"]
    org = rows[0]["org"]
    final = _indexed_pin(org, rows)
    if (prior["origin"] != "synthetic" or len(rows) < 3 or prior["digest"] != final
            or prior["restarted"] != _complete(rows)):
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
        pins = [first, second[1], third[1]]
        if prior["sourceDigests"] != pins:
            raise ValueError("source inventory changed")
        failed, target = root / "failed", root / "target"

        def sync(path):
            return FlowStore(local).sync_retirement_sources(
                org, rows, [second, third], path, current_digest=first,
                approved_digest=final, record_sources=True, **grants)

        def snapshot():
            return {p: p.read_bytes() for p in root.glob("*/*") if p.parent != target}

        before = snapshot()
        publish = FlowStore._publish

        def interrupt(store, raw):
            if store.path.name == "sources":
                raise OSError("interrupted")
            return publish(store, raw)

        with patch.object(FlowStore, "_publish", interrupt):
            failure = sync(failed)
        if failure != dict(status="unavailable", reason="write_error") or failed.exists() or before != snapshot():
            raise ValueError("receipt failure damaged inventory")
        retry = sync(target)
        if retry["status"] != "backed_up" or retry["digest"] != final or retry["transferred"] != 2:
            raise ValueError("restore failed")

        def restart(tenant=org, **changes):
            args = dict(approved_digest=final, receipt_digest=retry["receiptDigest"], **grants)
            return FlowStore(target).retirement_source_receipt(tenant, **{**args, **changes})

        expected = [dict(approvedPosition=i, sourceDigest=first, sourcePosition=i)
                    for i in range(1, len(rows)-1)]
        expected.extend([dict(approvedPosition=len(rows)-1, sourceDigest=pins[1], sourcePosition=1),
                         dict(approvedPosition=len(rows), sourceDigest=pins[2], sourcePosition=2)])
        restarted = restart()
        revoked = restart(allowed_refs=refs[:-1])
        other = restart("other", allowed_orgs=[org, "other"])
        if (restarted != dict(status="verified", items=expected) or revoked != dict(status="restricted")
                or other != revoked or before != snapshot() or sync(target).get("reason") != "occupied"
                or restart() != restarted):
            raise ValueError("unsafe receipt")
        receipt = target / "sources"
        raw = receipt.read_bytes()
        receipt.write_bytes(raw.replace(first.encode(), pins[2].encode(), 1))
        tampered = restart()
        receipt.unlink()
        missing = restart()
        if tampered != dict(status="unknown", reason="unverified_receipt") or missing != tampered:
            raise ValueError("unverified source accepted")
        receipt.write_bytes(raw)
        receipt.chmod(0o600)
        if restart() != restarted or restart(approved_digest=first) != dict(status="unknown"):
            raise ValueError("inventory mismatch")
        return dict(origin="synthetic", actual="unverified", digest=final, sourceDigests=pins,
                    failure=failure, retry=retry, restarted=restarted, revoked=revoked, other=other,
                    missing=missing, tampered=tampered)


class SourceReceiptTest(unittest.TestCase):
    def test_overlapping_sources(self):
        rows = []
        for i in range(4):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([21+i, 61+i]), str(i+1)*64, "harbor")
                rows.append(_entry(scope, *_prepare(Path(folder), scope)))
        groups = [rows[:-2], [rows[-2], rows[0]], [rows[0], rows[-1], rows[-2]]]
        prior = dict(origin="synthetic", trusted=rows, digest=_indexed_pin("harbor", rows),
                     restarted=_complete(rows), sourceDigests=[_indexed_pin("harbor", g) for g in groups])
        evidence = dict(parallel=dict(pm_ops_retirement_multi_source=prior))
        result = source_receipt_sample(evidence)
        self.assertEqual([i["sourcePosition"] for i in result["restarted"]["items"]], [1, 2, 1, 2])
        prior["sourceDigests"].reverse()
        with self.assertRaises(ValueError):
            source_receipt_sample(evidence)
