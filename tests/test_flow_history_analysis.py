import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope
from jjamtong.tools.evidence_web.flow_analysis import analyze_history


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def wrap(previous, evidence):
    return dict(schema="jjamtong.flow.v1", stage="improve", previous=previous, evidence=evidence)


class HistoryAnalysisTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "receipt"
        self.rows = [dict(traceSha256=k*64, startUnixNano="100", endUnixNano="170",
                          spanCount=n) for n, k in enumerate("fa", 1)]
        self.build = "b"*64
        collection = dict(buildSha256=self.build, sourceSha256="c"*64, logSha256="d"*64,
                          matchedSpans=3, mismatchedSpans=0, rejectedBatches=0,
                          conflictingSpans=0, status="matched", traces=self.rows)
        self.refresh = dict(collection=collection, comparison="unknown", status="reused",
                            missing=["deployment", "beforeAfterSamples"], previousCount=2,
                            currentCount=2, previousBuildSha256=self.build,
                            delta=dict(added=[], removed=[], changed=[]))
        self.history = dict(refresh=self.refresh, analysisSha256="e"*64,
                            sampleSha256=digest([self.build, self.rows[::-1]]))
        self.summary = dict(keyboard=True, widths=[360], requests=2, matchedSpans=3,
                            deployment="unknown", assets="unknown", events="unknown",
                            comparison="unknown", refresh="reused")

    def read(self, *, build=None, corrupt_store=False):
        gap = dict(reason="missing_scope", status="unknown")
        links = [dict(traceSha256=t["traceSha256"], observation="unknown", deployment=gap,
                      events=gap, assets=dict(status="unknown", reason="unverified_deployment"),
                      missing=["org", "environment", "service", "deployment", "resource"])
                 for t in self.rows]
        refresh = digest(wrap(self.history["analysisSha256"], self.refresh))
        store = digest(wrap(refresh, self.history)) if not corrupt_store else "0"*64
        join = dict(origin="recorded", history=self.history, relations=links, refreshSha256=refresh)
        pin = digest(wrap(store, join))
        screen = wrap(pin, dict(join=join, storeSha256=store, joinSha256=pin, screen=self.summary))
        self.path.write_bytes(encode(screen))
        scope = Scope("local", "review", pin, build or self.build, 1)
        return analyze_history(self.path, digest(screen), pin, scope=scope, permissions={scope: True})

    def test_order_and_reuse(self):
        result = self.read()
        self.assertEqual([(1, "f"*64), (2, "a"*64)],
                         [(r["number"], r["ref"]) for r in result["requests"]])
        self.assertEqual(result["addedRequests"], 0)
        self.assertEqual(result["comparison"], "unknown")
        self.refresh.update(status="recollected", previousCount=1)
        self.refresh["delta"]["added"] = ["f"*64]
        self.summary["refresh"] = "recollected"
        self.assertEqual(self.read()["addedRequests"], 1)

    def test_changed_build(self):
        self.refresh.update(previousBuildSha256="9"*64, delta=None, status="different-build")
        self.summary["refresh"] = "different-build"
        self.assertIsNone(self.read()["addedRequests"])
        with self.assertRaises(ValueError):
            self.read(build="9"*64)

    def test_damage_with_recomputed_outer_pins(self):
        with self.assertRaises(ValueError):
            self.read(corrupt_store=True)
        self.summary["requests"] = 1
        with self.assertRaises(ValueError):
            self.read()
        self.summary["requests"] = 2
        self.rows[0]["endUnixNano"] = "171"
        with self.assertRaises(ValueError):
            self.read()

    def test_denied_before_read(self):
        scope = Scope("local", "review", "a"*64, self.build, 1)
        self.assertEqual(analyze_history(self.path, "b"*64, "a"*64, scope=scope, permissions={}),
                         {"status": "authorization-restricted", "requests": []})


if __name__ == "__main__":
    unittest.main()
