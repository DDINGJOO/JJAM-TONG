from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def pair_manifest_sample(previous):
    ready, pair = previous["synthetic"], previous["pair"]
    rows = ready["records"]
    refs = [row["auditRef"] for row in rows]
    with TemporaryDirectory(dir=".") as directory:
        main, copy, index = (Path(directory) / n for n in ("first", "second", "index"))
        for path, key in ((main, "digest"), (copy, "replicaDigest")):
            if FlowStore(path).save_audit_outbox(ready, allowed_refs=refs) != pair[key]:
                raise ValueError("pair digest mismatch")
        saved = FlowStore(index).save_audit_pair_manifest(main, copy, pair, allowed_refs=refs)

        def resume(received, allowed=refs):
            return FlowStore(index).resume_audit_pair(
                saved["digest"], main, copy, rows, received, allowed_refs=allowed)

        intact = resume([])
        main.write_bytes(b"broken")
        fallback, matched, access = resume([]), resume(rows), resume([], [])
        main.unlink()
        copy.unlink()
        return dict(origin="synthetic", saved=saved, intact=intact, fallback=fallback,
                    matched=matched, access=access, lost=resume([]), pair=pair,
                    synthetic=fallback["batch"])


class PairManifestTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.main, self.copy, self.index = (Path(directory.name) / n for n in ("a", "b", "c"))
        self.refs = ["%08d-0000-4000-8000-000000000000" % i for i in range(2)]
        self.rows = audit_outbox_sample(self.refs)
        self.batch = dict(status="ready", records=self.rows, duplicate=[], conflict=[])
        pins = [FlowStore(p).save_audit_outbox(self.batch, allowed_refs=self.refs)
                for p in (self.main, self.copy)]
        self.pair = dict(status="protected", digest=pins[0], replicaDigest=pins[1])

    def save(self):
        return FlowStore(self.index).save_audit_pair_manifest(
            self.main, self.copy, self.pair, allowed_refs=self.refs)

    def resume(self, pin, **changes):
        args = dict(primary_path=self.main, replica_path=self.copy, audits=self.rows,
                    received=self.rows[:1], allowed_refs=self.refs)
        return FlowStore(self.index).resume_audit_pair(pin, **dict(args, **changes))

    def test_restart(self):
        result = pair_manifest_sample(dict(synthetic=self.batch, pair=self.pair))
        self.assertEqual(result["intact"]["verifiedCopies"], 2)
        self.assertEqual(result["fallback"], dict(status="ready", selected="replica",
                                                  verifiedCopies=1, batch=self.batch))
        self.assertEqual(result["matched"]["status"], "matched")
        self.assertEqual(result["access"], dict(status="restricted"))
        self.assertEqual(result["lost"]["reason"], "no_verified_copy")

    def test_receipts_access_and_alias(self):
        pin = self.save()["digest"]
        self.assertEqual(self.resume(pin, replica_path=self.main)["reason"], "alias")
        self.copy.unlink()
        self.assertEqual(self.resume(pin)["batch"]["records"], self.rows[1:])
        self.assertEqual(self.resume(pin, allowed_refs=self.refs[1:]), dict(status="restricted"))
        self.assertEqual(self.resume(pin, audits=self.rows[1:]), dict(status="unknown"))
        self.assertEqual(self.resume(pin, received=None), dict(status="unknown"))

    def test_version_and_tamper(self):
        pin = self.save()["digest"]
        doc = json.loads(self.index.read_bytes())
        doc["schema"] = "future"
        raw = json.dumps(doc).encode()
        self.index.write_bytes(raw)
        self.assertEqual(self.resume(pin)["reason"], "invalid_manifest")
        self.assertEqual(self.resume(sha256(raw).hexdigest()), dict(status="unsupported"))
        self.assertEqual(self.save()["reason"], "publication_conflict")
        self.assertEqual(self.index.read_bytes(), raw)

    def test_write_failure_and_retry(self):
        before = self.main.read_bytes()
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", side_effect=OSError):
            self.assertEqual(self.save()["reason"], "write_error")
        self.assertFalse(self.index.exists())
        saved = self.save()
        self.assertEqual(saved["status"], "saved")
        self.assertEqual(self.save(), saved)
        for path in (self.main, self.copy):
            self.assertEqual(path.read_bytes(), before)
