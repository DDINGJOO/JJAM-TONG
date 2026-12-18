from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.test_audit_pair_rotation import _generation
from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _rotate(index, args, received):
    result = FlowStore(index).rotate_audit_pair(received=received, **args)
    return dict(digest=result["saved"]["digest"], primary_path=args["next_primary"],
                replica_path=args["next_replica"], audits=args["audits"], received=received,
                previous_manifest=index, previous_digest=args["digest"],
                previous_primary=args["primary_path"], previous_replica=args["replica_path"],
                rotation_receipts=received, allowed_refs=args["allowed_refs"])


def fallback_sample(rotation):
    with TemporaryDirectory(dir=".") as root:
        index, args, pair, saved = _generation(Path(root), rotation["synthetic"])
        if pair != rotation["pair"] or saved != rotation["saved"]:
            raise ValueError("generation mismatch")
        params = _rotate(index, args, [])
        latest = args["next_manifest"]

        def restart(**changes):
            return FlowStore(latest).resume_audit_generation(**dict(params, **changes))

        first = restart()
        latest.unlink()
        recovered = restart()
        matched = restart(received=args["audits"])
        access = restart(allowed_refs=[])
        missing = restart(received=None)
        _rotate(index, args, [])
        return dict(origin="synthetic", first=first, recovered=recovered, matched=matched,
                    access=access, missing=missing, restored=restart(), synthetic=recovered["batch"],
                    pair=pair, saved=saved)


class GenerationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.rows = audit_outbox_sample(["%08d-0000-4000-8000-000000000000" % i for i in range(3)])
        self.batch = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        self.index, self.args, self.pair, self.saved = _generation(Path(directory.name), self.batch)
        self.latest = self.args["next_manifest"]
        self.kw = _rotate(self.index, self.args, self.rows[:1])

    def resume(self, **changes):
        return FlowStore(self.latest).resume_audit_generation(**dict(self.kw, **changes))

    def test_missing_manifest_and_restore(self):
        sample = fallback_sample(dict(synthetic=self.batch, pair=self.pair, saved=self.saved))
        self.assertEqual(sample["first"], sample["restored"])
        self.assertEqual(sample["missing"], dict(status="unknown"))
        self.assertEqual(sample["access"], dict(status="restricted"))
        self.assertEqual(sample["matched"]["status"], "matched")
        self.latest.unlink()
        current = self.resume(received=self.rows[:2])
        self.assertEqual(current["generation"], "previous")
        self.assertFalse(current["repaired"])
        self.assertEqual(current["batch"]["records"], self.rows[2:])
        self.assertFalse(self.latest.exists())
        self.assertEqual(self.resume(received=[])["reason"], "receipt_regression")
        self.assertEqual(self.resume(received=[dict(self.rows[0], atUnix=1)]), dict(status="partial"))
        self.assertEqual(self.resume(rotation_receipts=None), dict(status="unknown"))
        self.assertEqual(self.resume(digest="0"*64)["reason"], "generation_mismatch")
        self.assertEqual(self.resume(allowed_refs=self.args["allowed_refs"][1:]), dict(status="restricted"))

    def test_lost_copies_and_retry(self):
        before = {p: p.read_bytes() for p in (self.index, self.args["primary_path"],
                                              self.args["replica_path"])}
        self.kw["primary_path"].unlink()
        self.assertEqual(self.resume()["generation"], "latest")
        self.kw["replica_path"].unlink()
        self.assertEqual(self.resume()["batch"]["records"], self.rows[1:])
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        _rotate(self.index, self.args, self.rows[:1])
        self.assertEqual(self.resume()["generation"], "latest")

    def test_integrity(self):
        self.assertEqual(self.resume(digest="0"*64)["reason"], "invalid_manifest")
        self.index.write_bytes(b"damaged")
        self.assertEqual(self.resume()["generation"], "latest")
        self.latest.unlink()
        self.assertEqual(self.resume(), dict(status="unknown", reason="invalid_manifest"))
