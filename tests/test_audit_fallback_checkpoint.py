from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_generation_fallback import _rotate, fallback_sample
from tests.test_audit_pair_rotation import _generation
from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _targets(root):
    return dict(next_primary=root / "primary", next_replica=root / "replica",
                next_manifest=root / "handoff")


def _restart(params, result):
    return FlowStore(params["next_manifest"]).resume_audit_pair(
        result["saved"]["digest"], params["next_primary"], params["next_replica"],
        params["audits"], params["received"], allowed_refs=params["allowed_refs"])


def checkpoint_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_generation_fallback"]
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        index, args, pair, saved = _generation(root, prior["synthetic"])
        if prior["origin"] != "synthetic" or pair != prior["pair"] or saved != prior["saved"]:
            raise ValueError("fallback source mismatch")
        latest = args["next_manifest"]
        params = _rotate(index, args, [])
        latest.unlink()
        recovered = FlowStore(latest).resume_audit_generation(**params)
        if recovered != prior["recovered"] or recovered["batch"] != prior["synthetic"]:
            raise ValueError("recovered batch mismatch")
        originals = {p: p.read_bytes() for p in root.iterdir()}
        params.update(_targets(root))

        def checkpoint(**changes):
            return FlowStore(latest).checkpoint_audit_fallback(**dict(params, **changes))

        missing = checkpoint(received=None)
        matched = checkpoint(received=params["audits"])
        access = checkpoint(allowed_refs=[])
        failures = []
        publish = FlowStore._publish
        for key in ("next_primary", "next_replica", "next_manifest"):
            def fail(store, raw):
                if store.path == params[key]:
                    raise OSError
                return publish(store, raw)

            with patch.object(FlowStore, "_publish", fail):
                failure = checkpoint()
            if failure["reason"] != "write_error" or params["next_manifest"].exists():
                raise ValueError("incomplete checkpoint published")
            failures.append(failure)
        result = checkpoint()
        restarted = _restart(params, result)
        if (latest.exists() or originals != {p: p.read_bytes() for p in originals}
                or restarted["verifiedCopies"] != 2 or restarted["batch"] != recovered["batch"]):
            raise ValueError("checkpoint restart mismatch")
        return dict(origin="synthetic", synthetic=restarted["batch"], restarted=restarted,
                    matched=matched, missing=missing, access=access, failures=failures, **result)


class FallbackCheckpointTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.rows = audit_outbox_sample(["%08d-0000-4000-8000-000000000000" % i for i in range(3)])
        self.batch = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        index, args, self.pair, self.saved = _generation(self.root, self.batch)
        self.params = dict(_rotate(index, args, self.rows[:1]), **_targets(self.root))
        self.latest = args["next_manifest"]
        self.params["received"] = self.rows[:2]

    def checkpoint(self, **changes):
        return FlowStore(self.latest).checkpoint_audit_fallback(**dict(self.params, **changes))

    def test_reprotect_after_interruptions(self):
        prior = fallback_sample(dict(synthetic=self.batch, pair=self.pair, saved=self.saved))
        evidence = dict(parallel=dict(pm_ops_audit_generation_fallback=prior))
        result = checkpoint_sample(evidence)
        self.assertEqual([x["stage"] for x in result["failures"]], ["copy", "copy", "manifest"])
        self.assertEqual(result["synthetic"], self.batch)
        self.assertEqual(result["access"], dict(status="restricted"))
        self.assertEqual(result["missing"], dict(status="unknown"))
        self.assertEqual(result["matched"], dict(status="matched"))
        prior["recovered"]["generation"] = "latest"
        with self.assertRaises(ValueError):
            checkpoint_sample(evidence)

    def test_partial_receipts(self):
        self.assertEqual(self.checkpoint()["reason"], "latest_available")
        self.latest.unlink()
        self.assertEqual(self.checkpoint(next_manifest=self.latest)["reason"], "alias")
        self.assertEqual(self.checkpoint(next_primary=self.params["primary_path"])["reason"], "alias")
        result = self.checkpoint()
        self.assertEqual(result, self.checkpoint())
        reopened = _restart(self.params, result)
        self.assertEqual(reopened["verifiedCopies"], 2)
        self.assertEqual(reopened["batch"]["records"], self.rows[2:])
        self.assertFalse(self.latest.exists())

    def test_no_publication(self):
        self.latest.unlink()
        self.assertEqual(self.checkpoint(received=[])["reason"], "receipt_regression")
        self.assertEqual(self.checkpoint(rotation_receipts=None), dict(status="unknown"))
        self.assertEqual(self.checkpoint(received=[dict(self.rows[0], atUnix=0)]), dict(status="partial"))
        self.assertEqual(self.checkpoint(digest="0"*64)["reason"], "generation_mismatch")
        self.assertEqual(self.checkpoint(allowed_refs=self.params["allowed_refs"][1:]), dict(status="restricted"))
        self.params["previous_manifest"].write_bytes(b"damaged")
        self.assertEqual(self.checkpoint()["reason"], "invalid_manifest")
        for path in _targets(self.root).values():
            self.assertFalse(path.exists())
