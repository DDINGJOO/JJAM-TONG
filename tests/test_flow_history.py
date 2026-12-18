import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.flow_store import FlowStore


class HistoryTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pin = "a" * 64
        self.row = dict(traceSha256="b" * 64, startUnixNano="10",
                        endUnixNano="20", spanCount=2)
        self.collection = dict(buildSha256="c" * 64, sourceSha256="d" * 64,
                               logSha256="e" * 64, traces=[self.row], matchedSpans=2,
                               status="matched", rejectedBatches=0, conflictingSpans=0,
                               mismatchedSpans=0)
        self.refresh = dict(collection=self.collection, status="reused",
                            previousBuildSha256="c" * 64, previousCount=1, currentCount=1,
                            delta=dict(added=[], removed=[], changed=[]), comparison="unknown",
                            missing=["deployment", "beforeAfterSamples"])

    def save(self, name="history", expected=None):
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="improve",
                              previous=self.pin, evidence=self.refresh)).encode()
        path = self.root / "input"
        path.write_bytes(raw)
        refresh = sha256(raw).hexdigest()
        target = self.root / name
        digest = FlowStore(target).save_history(path, refresh, expected or self.pin)
        return digest, FlowStore(target).load_history(digest, refresh, self.pin)

    def test_replay_and_distinct_processing(self):
        digest, first = self.save()
        self.assertEqual((digest, first), self.save())
        self.assertEqual(first["refresh"]["currentCount"], 1)
        self.pin = "f" * 64
        with self.assertRaises(ValueError):
            self.save()
        second, result = self.save("second")
        self.assertNotEqual(digest, second)
        self.assertEqual(first["sampleSha256"], result["sampleSha256"])
        self.assertEqual(sha256((self.root / "history").read_bytes()).hexdigest(), digest)

    def test_changed_interval_and_build(self):
        _, first = self.save()
        self.row["endUnixNano"] = "21"
        self.refresh.update(status="recollected")
        self.refresh["delta"]["changed"] = [self.row["traceSha256"]]
        _, changed = self.save("changed")
        self.assertNotEqual(first["sampleSha256"], changed["sampleSha256"])
        self.collection["buildSha256"] = "9" * 64
        self.refresh.update(status="different-build", delta=None)
        _, other = self.save("other")
        self.assertNotEqual(changed["sampleSha256"], other["sampleSha256"])
        self.assertIsNone(other["refresh"]["delta"])

    def test_incomplete(self):
        self.collection.update(status="partial", rejectedBatches=1)
        with self.assertRaises(ValueError):
            self.save()
        self.refresh.update(status="partial", delta=None)
        _, partial = self.save()
        self.assertEqual(partial["refresh"]["comparison"], "unknown")
        self.collection.update(status="unresolved", traces=[], matchedSpans=0)
        self.refresh.update(status="unresolved", currentCount=0)
        self.assertIsNone(self.save("empty")[1]["sampleSha256"])

    def test_parent_and_corruption(self):
        with self.assertRaises(ValueError):
            self.save(expected="0" * 64)
        digest, _ = self.save()
        pin = sha256((self.root / "input").read_bytes()).hexdigest()
        path = self.root / "history"
        for args in [(digest, pin, "0" * 64), (digest, "0" * 64, self.pin)]:
            with self.assertRaises(ValueError):
                FlowStore(path).load_history(*args)
        path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            FlowStore(path).load_history(digest, pin, self.pin)

    def test_inconsistent_delta(self):
        self.refresh["delta"]["changed"] = ["8" * 64]
        with self.assertRaises(ValueError):
            self.save()
