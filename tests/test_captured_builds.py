"""Exercise the file boundary with local synthetic logging-OTLP messages."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.captures import load_workspace
from experiments.web_preview.data import build_sample
from jjamtong.tools.evidence_web.unified import UnifiedWorkspace
from jjamtong.tools.method_evidence.evidence import RESOURCE_KEYS, digest


class CapturedBuilds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        indices, _, config = build_sample()
        self.indices = [self.save("input-%s" % n, item) for n, item in enumerate(indices)]
        index = indices[1]
        self.report = dict(schema="jjamtong.boot-evidence-smoke.v1", runtimeArtifactVerified=True,
                           analysisRunId=index["analysisRunId"], buildIdentity=index["buildIdentity"],
                           indexSha256=index["indexSha256"], telemetryConfigSha256=config)
        self.resource = dict(index["buildIdentity"], configSha256=config)

    def save(self, name, value):
        path = self.folder / name
        path.write_text(json.dumps(value))
        return path

    def pair(self, name, trace="e"*32, parent=None, **changes):
        attrs = [{"key": RESOURCE_KEYS[k], "value": {"stringValue": v}}
                 for k, v in self.resource.items()]
        span = dict(traceId=trace, spanId="1"*16, startTimeUnixNano="10", endTimeUnixNano="15",
                    parentSpanId=parent, name="payload-not-for-response")
        raw = self.save(name + ".log", dict(resource=dict(attributes=attrs), scopeSpans=[
            dict(spans=[span, dict(span, traceId="9"*32, spanId="2"*16)])]))
        report = dict(self.report, rawLogSha256=sha256(raw.read_bytes()).hexdigest(),
                      rawLogBytes=raw.stat().st_size, trace=dict(traceId=trace, status="OBSERVED"))
        report.update(changes)
        return self.save(name, report), raw

    def load(self, *pairs):
        return load_workspace(UnifiedWorkspace, self.indices, pairs)

    def test_pairing_recomputes_partial_and_does_not_publish_other_requests(self):
        workspace = self.load(self.pair("one", parent="8"*16), self.pair("two", "b"*32))
        self.assertEqual("local-read-only", workspace.context({})["mode"])
        self.assertEqual(2, workspace.context({})["buildEvidence"]["traces"])
        self.assertEqual({"e"*32, "b"*32}, {t["traceId"] for t in workspace.traces({})["traces"]})
        for item in workspace.snapshots({})["snapshots"]:
            ref = item["ref"]
            result = workspace.trace(dict(run_id=ref["run_id"], index_sha256=ref["index_sha256"],
                                          trace_id="e"*32))
            if ref["run_id"] == self.report["analysisRunId"]:
                self.assertEqual(2, item["recordedRequests"])
                self.assertEqual("PARTIAL", result["status"])
                self.assertNotIn("payload-not-for-response", json.dumps(result))
            else:
                self.assertEqual(0, item["recordedRequests"])
                self.assertEqual("MISMATCH", result["status"])
                self.assertFalse(result.get("spans"))

    def test_two_analyses_share_build_traces_but_keep_their_own_analysis_identity(self):
        again = json.loads(self.indices[1].read_text())
        again["analysisRunId"] = "independent-analysis"
        again["config"]["adapter"] = "alternate-adapter"
        again["configSha256"] = digest(again["config"])
        del again["indexSha256"]
        again["indexSha256"] = digest(again)
        self.indices.insert(0, self.save("reanalyzed", again))
        workspace = self.load(self.pair("original"))
        self.assertEqual(2, workspace.build_info["builds"])
        self.assertEqual(3, workspace.build_info["snapshots"])
        for item in workspace.snapshots({})["snapshots"]:
            ref = item["ref"]
            result = workspace.trace(dict(run_id=ref["run_id"], index_sha256=ref["index_sha256"],
                                          trace_id="e"*32))
            self.assertEqual(int(bool(result["spans"])), item["recordedRequests"])
            self.assertEqual(ref["run_id"], result["analysisRunId"])
            self.assertEqual(item["analysisConfigSha256"], result["analysisConfigSha256"])

    def test_unconfigured_has_no_example_and_no_fake_trace(self):
        workspace = load_workspace(UnifiedWorkspace, [], [])
        self.assertEqual([], workspace.snapshots({})["snapshots"])
        self.assertEqual("not-configured", workspace.traces({})["source"])
        self.assertEqual([], self.load().traces({})["traces"])

    def test_mismatched_pair_and_changed_index_are_rejected(self):
        for changes in [dict(indexSha256="0"*64), dict(runtimeArtifactVerified=False),
                        dict(buildIdentity={}), dict(analysisRunId="elsewhere"),
                        dict(rawLogSha256="b"*64), dict(rawLogBytes=1),
                        dict(telemetryConfigSha256="c"*64), dict(schema="unknown")]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load(self.pair("mismatch", **changes))
        index = json.loads(self.indices[1].read_text())
        index["buildIdentity"]["module"] = "moved"
        self.indices[1].write_text(json.dumps(index))
        with self.assertRaises(ValueError):
            self.load(self.pair("tamper"))

    def test_foreign_artifact_or_missing_trace_cannot_be_reported_as_observed(self):
        self.resource["artifactSha256"] = "d"*64
        with self.assertRaises(ValueError):
            self.load(self.pair("foreign"))
        self.resource.update(self.report["buildIdentity"])
        report, log = self.pair("missing")
        data = json.loads(report.read_text())
        data["trace"]["traceId"] = "c"*32
        report.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            self.load((report, log))

    def test_duplicate_request_mixed_configuration_and_total_limit(self):
        pair = self.pair("initial")
        with self.assertRaises(ValueError):
            self.load(pair, self.pair("same"))
        with self.assertRaises(ValueError):
            self.load(pair, self.pair("new", "b"*32, telemetryConfigSha256="4"*64))
        with patch("jjamtong.tools.evidence_web.captures.MAX_BYTES", self.indices[0].stat().st_size + 1):
            with self.assertRaisesRegex(ValueError, "combined"):
                self.load(pair)


if __name__ == "__main__":
    unittest.main()
