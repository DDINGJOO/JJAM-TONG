import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.flow_store import FlowStore


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class HistoryCycleTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "archive"
        self.parent = "1" * 64
        rows = [dict(traceSha256=key * 64, spanCount=1, startUnixNano="10",
                     endUnixNano="15") for key in ("f", "a")]
        collection = dict(sourceSha256="2" * 64, logSha256="3" * 64,
                          buildSha256="4" * 64, matchedSpans=2, mismatchedSpans=0,
                          rejectedBatches=0, conflictingSpans=0, status="matched",
                          traces=rows)
        self.refresh = dict(collection=collection, previousBuildSha256="4" * 64,
                            previousCount=2, currentCount=2, comparison="unknown",
                            status="reused", missing=["deployment", "beforeAfterSamples"],
                            delta=dict(added=[], removed=[], changed=[]))

    def save(self, canonical=True):
        record = dict(schema="jjamtong.flow.v1", stage="improve",
                      previous=self.parent, evidence=self.refresh)
        raw = compact(record) if canonical else json.dumps(record, indent=2).encode()
        source = self.path.with_name("update")
        source.write_bytes(raw)
        pin = sha256(raw).hexdigest()
        digest = FlowStore(self.path).save_history(source, pin, self.parent)
        return digest, pin, self.parent

    def test_reopen_and_parent(self):
        digest, pin, parent = self.save()
        store = FlowStore(self.path)
        result = store.load_canonical_history(digest, pin, parent)
        self.assertEqual(result["refresh"], self.refresh)
        with self.assertRaises(ValueError):
            store.load_canonical_history(digest, pin, "9" * 64)

    def rewrite(self, record, pin):
        raw = compact(record)
        self.path.write_bytes(raw)
        args = sha256(raw).hexdigest(), pin, self.parent
        store = FlowStore(self.path)
        self.assertEqual(store.load_history(*args), record["evidence"])
        with self.assertRaises(ValueError):
            store.load_canonical_history(*args)

    def test_changed_interval_with_recomputed_sample_and_store(self):
        _, pin, _ = self.save()
        record = json.loads(self.path.read_bytes())
        history = record["evidence"]
        current = history["refresh"]["collection"]
        current["traces"][0]["endUnixNano"] = "18"
        rows = sorted(current["traces"], key=lambda row: row["traceSha256"])
        history["sampleSha256"] = sha256(compact([current["buildSha256"], rows])).hexdigest()
        self.rewrite(record, pin)

    def test_source_change_outside_sample(self):
        _, pin, _ = self.save()
        record = json.loads(self.path.read_bytes())
        record["evidence"]["refresh"]["collection"]["logSha256"] = "5" * 64
        self.rewrite(record, pin)

    def test_legacy_json(self):
        args = self.save(canonical=False)
        store = FlowStore(self.path)
        self.assertEqual(store.load_history(*args)["refresh"], self.refresh)
        with self.assertRaises(ValueError):
            store.load_canonical_history(*args)
