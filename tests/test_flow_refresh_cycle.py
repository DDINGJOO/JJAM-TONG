from hashlib import sha256
import json
import unittest

import test_flow_collect as fixtures
from jjamtong.tools.evidence_web.flow_collect import refresh
from jjamtong.tools.evidence_web.flow_store import _history


class RefreshCycleTest(unittest.TestCase):
    def setUp(self):
        self.files = f = fixtures.FlowCollectTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        first = f.batch()
        f.trace = "2" * 32
        current = f.read(first + f.batch(start="75", end="80"))
        self.path = f.source.with_name("analysis")
        build = current["buildSha256"]
        prior = dict(collection=current, comparison="unknown", status="reused",
                     previousBuildSha256=build, previousCount=2, currentCount=2,
                     missing=["deployment", "beforeAfterSamples"],
                     delta=dict(added=[], changed=[], removed=[]))
        sample = _history(prior, "a"*64)["sampleSha256"]
        rows = [dict(number=i, ref=t["traceSha256"], spans=1, kind="observed",
                     startUnixNano=t["startUnixNano"],
                     spanWindowNs=int(t["endUnixNano"]) - int(t["startUnixNano"]))
                for i, t in enumerate(reversed(current["traces"]), 1)]
        self.data = dict(source="recorded", collection="matched", status="partial",
                         comparison="unknown", requests=rows, joinSha256="b"*64,
                         buildSha256=build, sampleSha256=sample, refresh="reused",
                         addedRequests=0, inputs={k: current[k] for k in
                                                 ("sourceSha256", "logSha256")})

    def run_refresh(self, stage="improve", **changes):
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage=stage,
                              previous="c"*64, evidence=dict(self.data, **changes))).encode()
        self.path.write_bytes(raw)
        return refresh(self.path, sha256(raw).hexdigest(), self.files.source, self.files.log)

    def test_order_independent_and_changed_interval(self):
        self.assertEqual(self.run_refresh()["status"], "reused")
        self.files.log.write_text(self.files.batch(start="75", end="81"))
        result = self.run_refresh(refresh="recollected", addedRequests=1)
        self.assertEqual(result["delta"], dict(added=[], removed=[self.data["requests"][0]["ref"]],
                                               changed=[self.data["requests"][1]["ref"]]))

    def test_inconsistent_or_incomplete(self):
        for changes in (dict(buildSha256="d"*64), dict(collection="partial"),
                        dict(addedRequests=True), dict(addedRequests=1),
                        dict(refresh="different-build"), dict(sampleSha256=None)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.run_refresh(**changes)
        self.data["requests"][0]["spanWindowNs"] += 1
        with self.assertRaises(ValueError):
            self.run_refresh()

    def test_initial_and_missing_history(self):
        with self.assertRaises(ValueError):
            self.run_refresh("analysis")
        for key in ("sampleSha256", "refresh", "addedRequests"):
            self.data.pop(key)
            with self.assertRaises(ValueError):
                self.run_refresh()
        self.assertEqual(self.run_refresh("analysis")["status"], "reused")

    def test_changed_input_build(self):
        self.files.source.write_text(json.dumps(dict(buildIdentity=dict(
            self.files.identity, module="moved"))))
        result = self.run_refresh()
        self.assertEqual(result["status"], "different-build")
        self.assertIsNone(result["delta"])
