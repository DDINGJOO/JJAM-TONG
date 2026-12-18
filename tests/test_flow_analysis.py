import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope
from jjamtong.tools.evidence_web.flow_analysis import analyze_flow


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(encode(data)).hexdigest()


def envelope(stage, previous, evidence):
    return dict(schema="jjamtong.flow.v1", stage=stage, previous=previous, evidence=evidence)


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.screen, self.join = Path(tmp.name)/"receipt", Path(tmp.name)/"bundle"
        traces = [dict(traceSha256=k*64, startUnixNano="100", endUnixNano="170", spanCount=n)
                  for n, k in enumerate("fa", 1)]
        self.stored = dict(buildSha256="b"*64, sourceSha256="c"*64, logSha256="d"*64,
                           matchedSpans=3, mismatchedSpans=0, rejectedBatches=0,
                           conflictingSpans=0, status="matched", traces=traces)
        gap = dict(reason="missing_scope", status="unknown")
        links = [dict(traceSha256=t["traceSha256"], observation="unknown", deployment=gap,
                      events=gap, assets=dict(status="unknown", reason="unverified_deployment"),
                      missing=["org", "environment", "service", "deployment", "resource"])
                 for t in traces]
        self.data = dict(collectionSha256="e"*64, stored=self.stored, relations=links, origin="recorded")
        self.summary = dict(keyboard=True, widths=[420, 1200], matchedSpans=3, requests=2,
                            verifiedBuild=True, unknown=["deployment", "assets", "events"])
        self.save()

    def save(self):
        store = envelope("store", self.data["collectionSha256"], self.stored)
        join = envelope("join", digest(store), self.data)
        self.join.write_bytes(encode(join))
        self.pin = digest(join)
        self.scope = Scope("review", "offline", self.pin, "b"*64, 2)
        receipt = dict(joinSha256=self.pin, join=self.data, screen=self.summary)
        self.doc = envelope("screen", self.pin, receipt)
        self.screen.write_bytes(encode(self.doc))

    def read(self, **changes):
        return analyze_flow(self.screen, digest(self.doc), self.join, self.pin,
                            scope=self.scope._replace(**changes), permissions={self.scope: True})

    def test_screen_order_and_uncertainty(self):
        result = self.read()
        self.assertEqual([(1, "f"*64, 1), (2, "a"*64, 2)],
                         [(r["number"], r["ref"], r["spans"]) for r in result["requests"]])
        self.assertEqual(result["comparison"], "unknown")
        self.assertIn("freshness-unknown", result["queryGaps"])
        self.assertIn("deployment", result["missing"])
        self.assertEqual(result["requests"][1]["spanWindowNs"], 70)

    def test_grants(self):
        for change in (dict(environment="elsewhere"), dict(build="a"*64), dict(service="other")):
            self.assertEqual(self.read(**change), dict(status="authorization-restricted", requests=[]))

    def test_replaced_build(self):
        self.stored["buildSha256"] = "a"*64
        self.save()
        with self.assertRaises(ValueError):
            self.read()

    def test_corrupt_join(self):
        self.join.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.read()

    def test_different_screen_request(self):
        self.stored["traces"].reverse()
        self.screen.write_bytes(encode(self.doc))
        with self.assertRaises(ValueError):
            self.read()

    def test_invented_environment(self):
        self.data["relations"][0]["environment"] = "other"
        self.save()
        with self.assertRaises(ValueError):
            self.read()

    def test_missing_requests(self):
        self.stored.update(traces=[], matchedSpans=0, status="unresolved")
        self.data["relations"] = []
        self.summary.update(verifiedBuild=False, matchedSpans=0, requests=0, unknown=[])
        self.save()
        self.assertEqual(self.read()["status"], "unresolved")
