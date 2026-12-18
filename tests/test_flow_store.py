from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.flow_store import FlowStore


class FlowStoreTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "summary"
        self.path = root / "first"
        self.store = FlowStore(self.path)
        self.data = dict(status="matched", buildSha256="a"*64, sourceSha256="b"*64,
                         logSha256="c"*64, matchedSpans=2, mismatchedSpans=0,
                         rejectedBatches=0, conflictingSpans=0,
                         traces=[dict(traceSha256="d"*64, spanCount=2,
                                      startUnixNano="9", endUnixNano="10")])

    def collect(self):
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                              evidence=self.data)).encode()
        self.source.write_bytes(raw)
        return sha256(raw).hexdigest()

    def test_retry_and_versions(self):
        first = self.collect()
        digest = self.store.save(self.source, first)
        before = self.path.stat()
        self.assertEqual(digest, FlowStore(self.path).save(self.source, first))
        self.assertEqual(before.st_mtime_ns, self.path.stat().st_mtime_ns)
        self.assertEqual(0o600, before.st_mode & 0o777)
        self.data["buildSha256"] = "f"*64
        second = self.collect()
        for key in (first, second):
            with self.assertRaises(ValueError):
                self.store.save(self.source, key)
        other = FlowStore(self.path.with_name("second"))
        updated = other.save(self.source, second)
        self.assertEqual(self.data, other.load(updated, second))
        self.assertEqual("a"*64, FlowStore(self.path).load(digest, first)["buildSha256"])
        with self.assertRaises(ValueError):
            other.load(updated, first)

    def test_damage_is_not_overwritten(self):
        key = self.collect()
        digest = self.store.save(self.source, key)
        raw = self.path.read_bytes()
        for damaged in (raw[:-1], raw.replace(b"a"*64, b"e"*64)):
            self.path.write_bytes(damaged)
            with self.assertRaises(ValueError):
                FlowStore(self.path).load(digest, key)
            with self.assertRaises(ValueError):
                self.store.save(self.source, key)
            self.assertEqual(damaged, self.path.read_bytes())

    def test_reject_inconsistent_or_unexpected_fields(self):
        for changes in (dict(matchedSpans=True), dict(rejectedBatches=1),
                        dict(traces=[]), dict(payload="synthetic"), dict(logSha256="")):
            original = self.data.copy()
            self.data.update(changes)
            with self.assertRaises(ValueError):
                self.store.save(self.source, self.collect())
            self.assertFalse(self.path.exists())
            self.data = original

    def test_uncertainty_survives_reopening(self):
        for status in ("partial", "mismatch", "unresolved"):
            self.data.update(status=status, mismatchedSpans=1)
            if status != "partial":
                self.data.update(traces=[], matchedSpans=0)
            if status == "unresolved":
                self.data.update(rejectedBatches=1)
            key = self.collect()
            path = self.path.with_name(status)
            digest = FlowStore(path).save(self.source, key)
            self.assertEqual(self.data, FlowStore(path).load(digest, key))
