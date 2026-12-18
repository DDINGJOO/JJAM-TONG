import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _generation(root, batch):
    rows = batch["records"]
    refs = [row["auditRef"] for row in rows]
    primary, replica, manifest = (root / name for name in ("a", "b", "index"))
    pins = [FlowStore(p).save_audit_outbox(batch, allowed_refs=refs) for p in (primary, replica)]
    pair = dict(status="protected", digest=pins[0], replicaDigest=pins[1])
    saved = FlowStore(manifest).save_audit_pair_manifest(primary, replica, pair, allowed_refs=refs)
    args = dict(digest=saved["digest"], primary_path=primary, replica_path=replica,
                audits=rows, allowed_refs=refs, next_primary=root / "c", next_replica=root / "d",
                next_manifest=root / "next")
    return manifest, args, pair, saved


def _restart(args, rotated):
    return FlowStore(args["next_manifest"]).resume_audit_pair(
        rotated["saved"]["digest"], args["next_primary"], args["next_replica"],
        args["audits"], [], allowed_refs=args["allowed_refs"])


def rotation_sample(previous):
    with TemporaryDirectory(dir=".") as directory:
        index, args, pair, saved = _generation(Path(directory), previous["synthetic"])
        if pair != previous["pair"] or saved != previous["saved"]:
            raise ValueError("previous generation mismatch")
        rows = args["audits"]

        def rotate(received, **changes):
            return FlowStore(index).rotate_audit_pair(received=received, **dict(args, **changes))

        access = rotate([], allowed_refs=[])
        mismatch = rotate([], digest="0" * 64)
        matched = rotate(rows)
        rotated = rotate(rows[:-1])
        restarted = _restart(args, rotated)
        return dict(origin="synthetic", access=access, mismatch=mismatch, matched=matched,
                    restarted=restarted, synthetic=restarted["batch"], **rotated)


class RotationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.rows = audit_outbox_sample(["%08d-0000-4000-8000-000000000000" % i for i in range(3)])
        self.batch = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        self.index, self.args, self.pair, self.saved = _generation(Path(directory.name), self.batch)
        self.before = {p: p.read_bytes() for p in (self.index, self.args["primary_path"],
                                                  self.args["replica_path"])}

    def rotate(self, **changes):
        args = dict(self.args, received=self.rows[:1])
        return FlowStore(self.index).rotate_audit_pair(**dict(args, **changes))

    def test_partial_receipts_and_restart(self):
        result = rotation_sample(dict(synthetic=self.batch, pair=self.pair, saved=self.saved))
        self.assertEqual(result["synthetic"]["records"], self.rows[-1:])
        self.assertEqual(result["restarted"]["verifiedCopies"], 2)
        self.assertEqual(result["matched"], dict(status="matched"))
        self.assertEqual(result["access"], dict(status="restricted"))
        self.assertEqual(result["mismatch"]["reason"], "invalid_manifest")
        self.args["primary_path"].unlink()
        rotated = self.rotate()
        self.assertEqual(_restart(self.args, rotated)["batch"]["records"], self.rows[1:])
        self.assertEqual(rotated, self.rotate())

    def test_no_handoff(self):
        self.assertEqual(self.rotate(received=self.rows), dict(status="matched"))
        self.assertEqual(self.rotate(received=self.rows[:1] * 2), dict(status="partial"))
        self.assertEqual(self.rotate(allowed_refs=self.args["allowed_refs"][1:]), dict(status="restricted"))
        self.assertEqual(self.rotate(digest="0"*64)["reason"], "invalid_manifest")
        self.assertEqual(self.rotate(next_manifest=self.index)["reason"], "alias")
        os.link(self.args["primary_path"], self.args["next_replica"])
        self.assertEqual(self.rotate()["reason"], "alias")
        self.assertFalse(self.args["next_primary"].exists())
        self.assertFalse(self.args["next_manifest"].exists())

    def test_interrupted_rotation(self):
        publish = FlowStore._publish
        for path, stage in (("next_replica", "copy"), ("next_manifest", "manifest")):
            def fail(store, raw):
                if store.path == self.args[path]:
                    raise OSError
                return publish(store, raw)

            with patch.object(FlowStore, "_publish", fail):
                self.assertEqual(self.rotate(), dict(status="unavailable", reason="write_error", stage=stage))
            self.assertFalse(self.args["next_manifest"].exists())
            self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
        self.assertEqual(self.rotate(received=[])["reason"], "publication_conflict")
        self.assertFalse(self.args["next_manifest"].exists())
        result = _restart(self.args, self.rotate())
        self.assertEqual(result["verifiedCopies"], 2)
        self.assertEqual(result["batch"]["records"], self.rows[1:])
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
