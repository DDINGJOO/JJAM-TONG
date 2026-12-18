from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_checkpoint_completion import _inputs
from tests.test_audit_pair_rotation import _restart
from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _setup(root, batch):
    index, params, pair, saved = _inputs(root, batch)
    params["received"] = [dict(row) for row in params["audits"]]
    marker = FlowStore(index).audit_checkpoint_completion(publish=True, **params)
    reopened = FlowStore(index).audit_checkpoint_completion(**params)
    if marker["status"] != "complete" or marker != reopened:
        raise ValueError("missing completion")
    additions = audit_outbox_sample(["bbbbbbbb-1111-4222-8333-444444444444",
                                    "cccccccc-1111-4222-8333-444444444444"])
    params["allowed_refs"] += [row["auditRef"] for row in additions]
    params.update(next_primary=root / "left", next_replica=root / "right",
                  next_manifest=root / "successor", additions=additions)
    return index, params, dict(pair=pair, saved=saved, completed=marker, restarted=reopened)


def successor_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_checkpoint_completion"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic completion")
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        index, params, pins = _setup(root, prior["synthetic"])
        if any(prior[k] != value for k, value in pins.items()):
            raise ValueError("previous completion mismatch")
        originals = {p: p.read_bytes() for p in root.iterdir()}
        old, new = params["audits"], params["additions"]
        params["received"] += new[:1]

        def advance(**changes):
            return FlowStore(index).audit_completion_successor(**dict(params, **changes))

        empty = advance(additions=[], received=old)
        missing = advance(received=None)
        conflict = advance(additions=[dict(old[0], atUnix=old[0]["atUnix"] ^ 1)])
        access = advance(allowed_refs=params["allowed_refs"][:-1])
        publish = FlowStore._publish

        def fail(store, raw):
            if store.path == params["next_manifest"]:
                raise OSError
            return publish(store, raw)

        with patch.object(FlowStore, "_publish", fail):
            failure = advance()
        if (failure.get("reason") != "write_error" or params["next_manifest"].exists()
                or any(p.read_bytes() != raw for p, raw in originals.items())):
            raise ValueError("interrupted handoff")
        rotated = advance()
        restarted = _restart(dict(params, audits=new), rotated)
        if (restarted["verifiedCopies"] != 2 or restarted["batch"]["records"] != new[1:]
                or any(p.read_bytes() != raw for p, raw in originals.items())):
            raise ValueError("successor mismatch")
        return dict(origin="synthetic", synthetic=restarted["batch"], restarted=restarted,
                    empty=empty, missing=missing, conflict=conflict, access=access,
                    failure=failure, priorCompletion=pins["completed"], **rotated)


class SuccessorTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        rows = audit_outbox_sample(["aaaaaaa1-1111-4222-8333-444444444444",
                                    "aaaaaaa2-1111-4222-8333-444444444444"])
        self.batch = dict(status="ready", records=rows, duplicate=[], conflict=[])
        self.index, self.params, self.pins = _setup(Path(directory.name), self.batch)

    def advance(self, **changes):
        return FlowStore(self.index).audit_completion_successor(**dict(self.params, **changes))

    def test_restart_and_failure(self):
        prior = dict(origin="synthetic", synthetic=self.batch, **self.pins)
        evidence = dict(parallel=dict(pm_ops_audit_checkpoint_completion=prior))
        result = successor_sample(evidence)
        self.assertEqual(result["empty"], {"status": "matched"})
        self.assertEqual(result["conflict"]["status"], "partial")
        self.assertEqual(result["missing"], {"status": "unknown"})
        self.assertEqual(result["access"], {"status": "restricted"})
        self.assertEqual(result["failure"]["stage"], "manifest")
        self.assertEqual(result["synthetic"]["records"], self.params["additions"][1:])
        prior["restarted"] = {}
        with self.assertRaises(ValueError):
            successor_sample(evidence)

    def test_existing_and_new_receipts(self):
        rows, extra = self.params["audits"], self.params["additions"]
        self.assertEqual(self.advance(additions=rows)["status"], "matched")
        self.assertEqual(self.advance(received=rows + extra)["status"], "matched")
        self.assertEqual(self.advance(received=rows[:-1])["status"], "partial")
        self.assertEqual(self.advance(received=rows + extra * 2)["status"], "partial")
        self.assertFalse(self.params["next_manifest"].exists())
        rotated = self.advance(additions=rows + extra[::-1])
        self.assertEqual(_restart(dict(self.params, audits=extra), rotated)["batch"]["records"], extra)

    def test_invalid_completion(self):
        marker = self.params["completion_path"]
        self.assertEqual(self.advance(next_primary=marker)["reason"], "alias")
        self.assertEqual(self.advance(allowed_refs=self.params["allowed_refs"][1:]),
                         {"status": "restricted"})
        marker.write_bytes(b"changed")
        self.assertEqual(self.advance()["reason"], "completion_mismatch")
        self.assertFalse(self.params["next_primary"].exists())
