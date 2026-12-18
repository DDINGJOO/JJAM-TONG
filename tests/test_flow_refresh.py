from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import test_flow_collect as fixtures
from jjamtong.tools.evidence_web.flow_collect import refresh


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.example = fixtures.FlowCollectTest()
        self.example.setUp()
        self.addCleanup(self.example.doCleanups)
        self.line = self.example.batch()
        first = self.example.read(self.line)
        self.source, self.log = self.example.source, self.example.log
        self.analysis = self.source.with_name("prior")
        self.row = dict(number=1, ref=first["traces"][0]["traceSha256"], spans=1,
                        kind="observed", startUnixNano="31", spanWindowNs=31)
        self.data = dict(source="recorded", collection="matched", status="partial",
                         comparison="unknown", requests=[self.row], joinSha256="a"*64,
                         buildSha256=first["buildSha256"],
                         inputs={k: first[k] for k in ("sourceSha256", "logSha256")})
        self.save()

    def save(self):
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="analysis",
                              previous="b"*64, evidence=self.data)).encode()
        self.analysis.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()

    def read(self):
        return refresh(self.analysis, self.pin, self.source, self.log)

    def test_retry_and_duplicate(self):
        with patch("jjamtong.tools.evidence_web.flow_collect._collect", side_effect=AssertionError):
            first = self.read()
        self.assertEqual(first["status"], "reused")
        self.log.write_text(self.line * 2)
        second = self.read()
        self.assertEqual(second["status"], "recollected")
        for result in (first, second):
            self.assertEqual(result["delta"], dict(added=[], changed=[], removed=[]))
            self.assertEqual(result["currentCount"], 1)
            self.assertEqual(result["comparison"], "unknown")

    def test_new_trace_and_shifted_interval(self):
        shifted = self.example.batch(start=41, end=72)
        self.example.trace = "a"*32
        other = self.example.batch()
        self.log.write_text(other + shifted)
        ref = sha256(self.example.trace.encode()).hexdigest()
        self.assertEqual(self.read()["delta"],
                         dict(added=[ref], changed=[self.row["ref"]], removed=[]))
        self.log.write_text(other)
        self.assertEqual(self.read()["delta"]["removed"], [self.row["ref"]])

    def test_manifest_only_and_new_build(self):
        self.source.write_text(json.dumps(dict(buildIdentity=dict(
            self.example.identity, module="new"))))
        self.assertEqual(self.read()["status"], "different-build")
        self.log.write_text(self.example.batch(module="new"))
        result = self.read()
        self.assertEqual(result["collection"]["status"], "matched")
        self.assertIsNone(result["delta"])

    def test_incomplete_and_mixed(self):
        for log in (self.line + "bad {\n", self.line + self.example.batch(build="other"), ""):
            self.log.write_text(log)
            result = self.read()
            self.assertIsNone(result["delta"])
            self.assertIn(result["status"], ("partial", "unresolved"))

    def test_invalid_baseline(self):
        self.analysis.write_bytes(self.analysis.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.read()
        self.data["requests"].append(dict(self.row, number=2))
        self.save()
        with self.assertRaises(ValueError):
            self.read()
        self.data.update(requests=[self.row], collection="partial")
        self.save()
        with self.assertRaises(ValueError):
            self.read()
