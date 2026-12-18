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


def delta_chain_sample(evidence):
    prior = evidence["parallel"]["pm_ops_retirement_backup_delta"]
    entries, n = prior["trusted"], prior["transferred"]
    org = entries[0]["org"]
    base, first, middle = prior["previousDigest"], prior["deltaDigest"], prior["digest"]
    if (prior["origin"] != "synthetic" or type(n) is not int or not 0 < n < len(entries)
            or prior["restarted"] != _complete(entries)
            or prior["retry"] != dict(status="backed_up", digest=middle)
            or base != _indexed_pin(org, entries[:-n]) or first != _indexed_pin(org, entries[-n:])
            or middle != _indexed_pin(org, entries)):
        raise ValueError("unverified predecessor")
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        old, left, right, failed, target = (root / name for name in ("base", "d1", "d2", "failed", "final"))
        with TemporaryDirectory(dir=root) as scratch:
            pairs = {}

            def prepare(scope):
                part = Path(scratch) / str(len(pairs))
                part.mkdir()
                item = _entry(scope, *_prepare(part, scope))
                pairs[item["marker_digest"]] = (part / "backup", part / "replica")
                return item

            for e in entries:
                if prepare(_scope(e["batch"], e["partition_digest"], org)) != e:
                    raise ValueError("unexpected synthetic source")
            addition = prepare(_scope(_batch([86571, 86572]), "d" * 64, org))
            expanded = entries + [addition]
            latest = _indexed_pin(org, expanded)
            second = _indexed_pin(org, [addition])
            refs = [r["auditRef"] for e in expanded for r in e["batch"]["records"]]
            grants = dict(allowed_orgs=[org], allowed_refs=refs)
            for group, path, pin in ((entries[:-n], old, base), (entries[-n:], left, first),
                                     ([addition], right, second)):
                index = FlowStore(Path(scratch) / path.name)
                selected = {e["marker_digest"]: pairs[e["marker_digest"]] for e in group}
                if (index.save_retirement_manifest(org, group, indexed=True, **grants).get("digest") != pin
                        or index.backup_retirement_manifest(
                            org, selected, path, latest_digest=pin, **grants).get("digest") != pin):
                    raise ValueError("source generation changed")

        chain = [(left, first, middle), (right, second, latest)]

        def restore(steps=chain, destination=failed, organization=org, **changes):
            options = dict(grants, base_digest=base, latest_digest=latest)
            return FlowStore(old).apply_retirement_delta_chain(
                organization, steps, destination, **dict(options, **changes))

        def snapshot():
            return {p: p.read_bytes() for d in (old, left, right) for p in d.iterdir()}

        before = snapshot()
        missing = restore(chain[:1])
        reverse = restore(chain[::-1])
        wrong = restore([(left, first, latest), chain[1]])
        other = restore(organization="elsewhere", allowed_orgs=[org, "elsewhere"])
        denied = restore(allowed_refs=refs[:-1])
        nested = restore(destination=right / "nested")
        marker = right / "1.marker"
        marker.write_bytes(b"invalid")
        corrupt = restore()
        marker.write_bytes(before[marker])
        if (missing != dict(status="unknown", reason="digest_mismatch") or reverse != missing
                or wrong != missing or denied != dict(status="restricted") or other != denied
                or corrupt["status"] != "partial" or nested.get("reason") != "inside_source"
                or failed.exists()):
            raise ValueError("invalid chain accepted")
        publish = FlowStore._publish
        hits = []

        def interrupt(store, raw):
            if store.path.name == f"{len(expanded)}.checkpoint":
                hits.append(store.path.name)
                raise OSError("second delta write failed")
            return publish(store, raw)

        with patch.object(FlowStore, "_publish", interrupt):
            failure = restore()
        if (failure != dict(status="unavailable", reason="write_error") or len(hits) != 1
                or snapshot() != before or set(root.iterdir()) != {old, left, right}):
            raise ValueError("unfinished generation exposed")
        retry = restore(destination=target)
        if retry != dict(status="backed_up", digest=latest) or snapshot() != before:
            raise ValueError("retry changed source")
        for path in (old, left, right):
            path.rename(root / ("detached-" + path.name))
        restarted = FlowStore(target).check_retirement_backup(org, latest_digest=latest, **grants)
        if restarted != _complete(expanded):
            raise ValueError("replay not blocked")
        return dict(origin="synthetic", actual="unverified", trusted=expanded, previousDigest=base,
                    intermediateDigest=middle, deltaDigests=[first, second], digest=latest,
                    transferred=[n, 1], missing=missing, reverse=reverse, mismatch=wrong, other=other,
                    denied=denied, corrupt=corrupt, failure=failure, retry=retry, restarted=restarted)


class RetirementDeltaChainTest(unittest.TestCase):
    def test_multiple_pairs_in_first_delta(self):
        org, entries = "prairie", []
        for i in range(3):
            with TemporaryDirectory(dir=".") as folder:
                scope = _scope(_batch([51 + i, 61 + i]), str(i + 1) * 64, org)
                entries.append(_entry(scope, *_prepare(Path(folder), scope)))
        pin = _indexed_pin(org, entries)
        prior = dict(origin="synthetic", trusted=entries, digest=pin, transferred=2,
                     previousDigest=_indexed_pin(org, entries[:1]), deltaDigest=_indexed_pin(org, entries[1:]),
                     retry=dict(status="backed_up", digest=pin), restarted=_complete(entries))
        evidence = dict(parallel=dict(pm_ops_retirement_backup_delta=prior))
        result = delta_chain_sample(evidence)
        self.assertEqual(result["restarted"], _complete(result["trusted"]))
        self.assertEqual(len(result["trusted"]), 4)
        prior["deltaDigest"] = pin
        with self.assertRaises(ValueError):
            delta_chain_sample(evidence)
