from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_inventory import _entry
from tests.test_audit_retirement_restore import _prepare
from tests.test_audit_successor_link import _batch
from tests.test_retirement_manifest_downgrade import _indexed_pin
from tests.test_retirement_replacement_receipt import _receipt
from tests.test_retirement_source_quarantine import _addition
from jjamtong.tools.evidence_web.flow_store import FlowStore


def sample(evidence=None, selections=("2.marker",)):
    if evidence is None:
        org = "ferry"
        scopes = [_scope(_batch([11+i, 46+i]), str(i+1)*64, org) for i in range(3)]
    else:
        base = evidence["pm_ops_retirement_portable_backup"]
        prior = evidence["parallel"]["pm_ops_retirement_replenishment_provenance"]
        donor = evidence["pm_ops_retirement_replenishment_donor"]
        if any(row["origin"] != "synthetic" for row in (base, prior, donor)):
            raise ValueError("expected synthetic history")
        org = base["trusted"][0]["org"]
        if base["digest"] != _indexed_pin(org, base["trusted"]):
            raise ValueError("unverified inventory")
        scopes = [_scope(e["batch"], e["partition_digest"], org) for e in base["trusted"]]
        scopes.extend(_addition(i, org) for i in range(2))

    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)
        rows, pairs = [], {}
        for i, scope in enumerate(scopes):
            part = root / str(i)
            part.mkdir()
            row = _entry(scope, *_prepare(part, scope))
            rows.append(row)
            pairs[row["marker_digest"]] = part / "backup", part / "replica"
        refs = [r["auditRef"] for row in rows for r in row["batch"]["records"]]
        grants = dict(allowed_orgs=[org], allowed_refs=refs)
        digest = _indexed_pin(org, rows)
        restored, supply, target = (root / name for name in ("retained", "alternate", "new"))
        index = FlowStore(root / "inventory")
        if index.save_retirement_manifest(org, rows, indexed=True, **grants).get("digest") != digest:
            raise ValueError("invalid inventory")
        for side in (restored, supply):
            if index.backup_retirement_manifest(
                    org, pairs, side, latest_digest=digest, **grants).get("digest") != digest:
                raise ValueError("invalid bundle")
        items = ([dict(approvedPosition=i, sourceDigest=_indexed_pin(org, [row]), sourcePosition=1)
                  for i, row in enumerate(rows, 1)] if evidence is None else donor["restarted"]["items"])
        raw = _receipt(digest, items)
        pin = sha256(raw).hexdigest()
        old = []
        for i, row in enumerate(rows, 1):
            for kind in ("checkpoint", "marker"):
                name = f"{i}.{kind}"
                role = "donor" if name in selections else ("replica" if name == "1.checkpoint" else "primary")
                old.append(dict(position=i, kind=kind, role=role, sha256=row[kind + "_digest"]))
                if name not in selections:
                    (supply / name).unlink()  # independent supply has only the withdrawn parts
        audit = json.dumps(dict(schema="jjamtong.retirement-fragments.v1", approvedDigest=digest,
                                receiptDigest=pin, fragments=old), sort_keys=True, separators=(",", ":")).encode()
        previous = sha256(audit).hexdigest()
        if evidence is not None:
            expected = dict(status="repaired", digest=digest, receiptDigest=pin, provenanceDigest=previous)
            if (prior["retry"] != expected or donor["retry"] != dict(status="repaired", digest=digest, receiptDigest=pin)
                    or donor["restarted"]["status"] != "verified"
                    or prior["restarted"] != dict(status="verified", fragments=old)):
                raise ValueError("previous receipt or selection mismatch")
        if not FlowStore(restored / "sources")._publish(raw) or not FlowStore(restored / "fragments")._publish(audit):
            raise ValueError("invalid retained bundle")
        pins = dict(approved_digest=digest, receipt_digest=pin, **grants)

        def replace(tenant=org, copy=supply, destination=target, **options):
            return FlowStore(restored).replace_retirement_fragments(
                tenant, copy, destination, **{**pins, "provenance_digest": previous,
                                              "replica_digest": digest, **options})

        def contents(bundle):
            return {p.name: p.read_bytes() for p in bundle.iterdir()}

        original, supplied = contents(restored), contents(supply)
        controls = dict(revoked=replace(allowed_refs=refs[:-1]), other=replace("other", allowed_orgs=["other"]),
                        approval=replace(replica_digest="0"*64), wrong_receipt=replace(receipt_digest="0"*64),
                        wrong_audit=replace(provenance_digest="0"*64), alias=replace(copy=restored),
                        occupied=replace(destination=restored), inside=replace(destination=supply / "nested"))
        fragment = supply / selections[-1]
        fragment.unlink()
        controls["missing"] = replace()
        os.link(restored / fragment.name, fragment)
        controls["linked"] = replace()
        fragment.unlink()
        FlowStore(fragment)._publish(b"corrupt")
        controls["corrupt"] = replace()
        fragment.write_bytes(supplied[fragment.name])
        (supply / "manifest").write_bytes(b"other inventory")
        controls["other_manifest"] = replace()
        (supply / "manifest").write_bytes(supplied["manifest"])
        if any(r["status"] not in ("unknown", "partial", "conflict", "restricted", "unavailable")
               for r in controls.values()) or target.exists():
            raise ValueError("unverified replacement")
        rename = Path.rename

        def fail_final(path, to):
            if to == target:
                raise OSError("publication failed")
            return rename(path, to)

        with patch.object(Path, "rename", fail_final):
            failed = replace()
        if (failed != dict(status="unavailable", reason="write_error") or target.exists()
                or contents(restored) != original or contents(supply) != supplied):
            raise ValueError("non-atomic publication")
        retry = replace()
        new_pin = sha256((target / "fragments").read_bytes()).hexdigest()
        if (retry != dict(status="replaced", digest=digest, receiptDigest=pin,
                          previousDigest=previous, provenanceDigest=new_pin)
                or contents(restored) != original or contents(supply) != supplied
                or (target / "sources").read_bytes() != raw or (target / "previous-fragments").read_bytes() != audit
                or FlowStore(target).retirement_source_receipt(org, **pins) != dict(status="verified", items=items)):
            raise ValueError("lost source or history")

        def reopen(**options):
            return FlowStore(target).retirement_fragment_history(
                org, **{**pins, "previous_digest": previous, "provenance_digest": new_pin, **options})

        after = [dict(r, role="replica") if f"{r['position']}.{r['kind']}" in selections else r for r in old]
        restarted = reopen()
        if restarted != dict(status="verified", before=old, after=after):
            raise ValueError("incorrect replay")
        controls["unchanged"] = FlowStore(target).replace_retirement_fragments(
            org, supply, root / "unused", replica_digest=digest, provenance_digest=new_pin, **pins)
        controls["read_revoked"] = reopen(allowed_refs=[])
        controls["wrong_prior"] = reopen(previous_digest=new_pin)
        changed = json.loads(audit)
        changed["fragments"][0]["role"] = "primary"
        modified = json.dumps(changed).encode()
        (target / "previous-fragments").write_bytes(modified)
        controls["tampered"] = reopen()
        controls["unrelated_change"] = reopen(previous_digest=sha256(modified).hexdigest())
        report = dict(origin="synthetic", actual="unverified", failed=failed, retry=retry,
                      restarted=restarted, controls=controls)
        if str(root) in json.dumps(report):
            raise ValueError("path exposed")
        return report


class FragmentReplacementTest(unittest.TestCase):
    def test_pinned_retry_and_denials(self):
        result = sample()
        controls = result["controls"]
        for key in ("revoked", "other", "read_revoked"):
            self.assertEqual(dict(status="restricted"), controls[key])
        for key in ("approval", "other_manifest"):
            self.assertEqual(dict(status="conflict", reason="different_approval"), controls[key])
        self.assertEqual(dict(status="unchanged", reason="no_donor_fragments"), controls["unchanged"])
        self.assertEqual(dict(status="partial", reason="missing_fragment"), controls["missing"])
        self.assertEqual(dict(status="unknown", reason="invalid_fragment"), controls["corrupt"])
        for key in ("wrong_prior", "tampered", "wrong_audit"):
            self.assertEqual(dict(status="unknown", reason="unverified_provenance"), controls[key])
        self.assertEqual(dict(status="unknown", reason="unverified_replacement"), controls["unrelated_change"])
        self.assertEqual(dict(status="unknown", reason="invalid_replica"), controls["linked"])
        self.assertEqual("unverified_receipt", controls["wrong_receipt"]["reason"])

    def test_multiple_nonadjacent_donor_positions(self):
        history = sample(selections=("1.marker", "3.checkpoint"))["restarted"]
        self.assertEqual([1, 4], [i for i, pair in enumerate(zip(history["before"], history["after"]))
                                 if pair[0] != pair[1]])
