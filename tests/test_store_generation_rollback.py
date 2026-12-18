from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class GenerationTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.build = "a" * 64
        self.old, self.old_pins = self.generation("before", 1)
        self.now, self.pins = self.generation("current", 2)
        self.saved = self.old.path.read_bytes()

    def generation(self, name, count, build=None):
        store = FlowStore(self.root / name)
        rows = [dict(traceSha256=str(i) * 64, startUnixNano="4", endUnixNano="6",
                     spanCount=1) for i in range(count)]
        evidence = dict(status="matched" if count else "unresolved",
                        buildSha256=build or self.build, sourceSha256="b"*64,
                        logSha256="c"*64, traces=rows, matchedSpans=count,
                        mismatchedSpans=0, conflictingSpans=0, rejectedBatches=0)
        source = self.root / "input"
        source.write_bytes(json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                                           previous=None, evidence=evidence)).encode())
        pin = sha256(source.read_bytes()).hexdigest()
        return store, (store.save(source, pin), pin)

    def read(self):
        return self.now.load_generation(
            *self.pins, self.build, previous_path=self.old.path,
            previous_store_sha256=self.old_pins[0], previous_collection_sha256=self.old_pins[1])

    def blocked(self, reason):
        result = self.read()
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], reason)
        self.assertNotIn("evidence", result)

    def test_corruption_and_retry(self):
        good = self.now.path.read_bytes()
        self.now.path.write_bytes(b"truncated")
        result = self.read()
        self.assertEqual(result, dict(status="rolled_back", currentFailure="corrupt",
                                      missingRequestRange="unknown", storeSha256=self.old_pins[0],
                                      collectionSha256=self.old_pins[1],
                                      evidence=self.old.load(*self.old_pins)))
        self.assertEqual(self.now.path.read_bytes(), b"truncated")
        self.assertEqual(self.old.path.read_bytes(), self.saved)
        self.now.path.write_bytes(good)
        self.old.path.unlink()
        current = self.read()
        self.assertEqual(current["status"], "current")
        self.assertEqual(current["storeSha256"], self.pins[0])
        self.assertEqual(current["evidence"]["matchedSpans"], 2)

    def test_pinned_unsupported_generation(self):
        raw = self.now.path.read_bytes().replace(b"jjamtong.flow.v1", b"jjamtong.flow.v2")
        self.now.path.write_bytes(raw)
        self.blocked("digest_mismatch")
        self.pins = sha256(raw).hexdigest(), self.pins[1]
        result = self.read()
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(result["currentFailure"], "unsupported_schema")
        self.assertEqual(self.old.path.read_bytes(), self.saved)
        self.build = "f"*64
        self.blocked("different_build")

    def test_current_gate(self):
        with patch("jjamtong.tools.evidence_web.flow_store._read", side_effect=PermissionError) as read:
            self.blocked("restricted")
            read.assert_called_once()
        self.now, self.pins = self.generation("other", 2, "f"*64)
        self.blocked("different_build")
        self.now.path.unlink()
        self.blocked("missing")

    def test_previous_must_be_verified_and_complete(self):
        self.now.path.write_bytes(b"truncated")
        self.old_pins = "0"*64, self.old_pins[1]
        self.blocked("digest_mismatch")
        self.old_pins = sha256(self.saved).hexdigest(), "0"*64
        self.blocked("invalid_record")
        self.old, self.old_pins = self.generation("other", 1, "f"*64)
        self.blocked("different_build")
        self.old, self.old_pins = self.generation("empty", 0)
        self.blocked("incomplete_generation")
        self.old.path.chmod(0o644)
        self.blocked("restricted")
