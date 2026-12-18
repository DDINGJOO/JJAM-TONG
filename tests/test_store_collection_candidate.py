from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class CollectionCandidateTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.primary = root / "original"
        self.candidate = root / "collection"
        self.target = root / "next"
        self.first = dict(traceSha256="d" * 64, spanCount=1, startUnixNano="7", endUnixNano="9")
        self.extra = dict(self.first, traceSha256="e" * 64)
        self.original = self.document([self.first], logSha256="c" * 64)
        self.collection_pin = self.write(self.original)
        self.store_pin = FlowStore(self.primary).save(self.candidate, self.collection_pin)
        self.initial = self.primary.read_bytes()
        self.updated = self.document([self.extra, self.first])
        self.pin = self.write(self.updated)

    def document(self, traces, **changes):
        data = dict(status="matched", buildSha256="a" * 64, sourceSha256="b" * 64,
                    logSha256="f" * 64, matchedSpans=sum(t["spanCount"] for t in traces),
                    mismatchedSpans=0, rejectedBatches=0, conflictingSpans=0, traces=traces)
        return dict(data, **changes)

    def write(self, data):
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                              previous=None, evidence=data)).encode()
        self.candidate.write_bytes(raw)
        return sha256(raw).hexdigest()

    def save(self, status, **changes):
        args = dict(store_sha256=self.store_pin, collection_sha256=self.collection_pin,
                    candidate=self.candidate, candidate_sha256=self.pin, destination=self.target)
        result = FlowStore(self.primary).save_collection_candidate(**dict(args, **changes))
        self.assertEqual(status, result["status"])
        self.assertEqual(self.initial, self.primary.read_bytes())
        self.assertNotIn(str(self.primary.parent), json.dumps(result))
        self.assertNotIn(self.first["traceSha256"], json.dumps(result))
        return result

    def verify_retry(self):
        result = self.save("saved")
        self.assertEqual(1, result["added"])
        self.assertEqual(self.pin, result["collectionSha256"])
        self.assertEqual(sha256(self.target.read_bytes()).hexdigest(), result["storeSha256"])
        self.assertEqual(self.updated, FlowStore(self.target).load(result["storeSha256"], self.pin))
        self.assertEqual(self.original, FlowStore(self.primary).load(self.store_pin, self.collection_pin))

    def test_interrupted_write(self):
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", side_effect=OSError("private")):
            self.assertEqual({"status": "retry-required"}, self.save("retry-required"))
        self.assertFalse(self.target.exists())
        self.verify_retry()

    def test_response_lost_after_publication(self):
        publish = FlowStore._publish

        def lose_response(store, raw):
            self.assertTrue(publish(store, raw))
            raise OSError("private")

        with patch.object(FlowStore, "_publish", lose_response):
            self.save("retry-required")
        raw, inode = self.target.read_bytes(), self.target.stat().st_ino
        self.verify_retry()
        self.assertEqual((raw, inode), (self.target.read_bytes(), self.target.stat().st_ino))

    def test_conflicts_and_untrusted_pins(self):
        for field in ("store_sha256", "collection_sha256", "candidate_sha256"):
            self.save("invalid-input", **{field: "0" * 64})
        self.assertFalse(self.target.exists())
        self.save("conflict", destination=self.primary)
        self.target.write_bytes(b"unrelated")
        self.target.chmod(0o600)
        self.save("conflict")
        self.assertEqual(b"unrelated", self.target.read_bytes())

    def test_reject_non_extensions(self):
        for data, status in (
                (self.original, "unchanged"),
                (self.document([self.first]), "same-sample"),
                (dict(self.updated, buildSha256="2" * 64), "different-build"),
                (dict(self.updated, logSha256="c" * 64), "inconsistent-log"),
                (dict(self.updated, status="partial", rejectedBatches=1), "incomplete"),
                (self.document([self.extra]), "review-required"),
                (self.document([dict(self.first, endUnixNano="10"), self.extra]), "review-required")):
            self.save(status, candidate_sha256=self.write(data))
            self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
