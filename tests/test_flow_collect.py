import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.flow_collect import collect


class FlowCollectTest(unittest.TestCase):
    identity = dict(repository="hidden-project", revision="r1", build="release-3",
                    module="lib/core", artifactSha256="a" * 64)
    trace = "c" * 32

    def setUp(self):
        folder = TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "metadata"
        self.log = Path(folder.name) / "other-name"
        self.source.write_text(json.dumps(dict(buildIdentity=self.identity,
                                               root="never-open-this")))

    def batch(self, *, start="31", end="62", span="d", **changes):
        attributes = [
            dict(key="jjamtong." + ("artifact.sha256" if k == "artifactSha256" else k),
                 value=dict(stringValue=v))
            for k, v in dict(self.identity, **changes).items()
        ]
        record = dict(traceId=self.trace, spanId=span * 16, name="private-method",
                      startTimeUnixNano=start, endTimeUnixNano=end)
        message = dict(resource=dict(attributes=attributes), scopeSpans=[dict(spans=[record])])
        return "logger " + json.dumps(message) + "\n"

    def read(self, text):
        self.log.write_bytes(text.encode())
        return collect(self.source, self.log)

    def test_only_matching_spans_and_fingerprints_are_retained(self):
        line = self.batch()
        text = "startup\n" + line + line + self.batch(span="e", start=17, end=45)
        result = self.read(text)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["matchedSpans"], 2)
        self.assertEqual(result["traces"], [
            dict(traceSha256=sha256(self.trace.encode()).hexdigest(), spanCount=2,
                 startUnixNano="17", endUnixNano="62")])
        self.assertEqual(result["logSha256"], sha256(text.encode()).hexdigest())
        self.assertEqual(result["sourceSha256"], sha256(self.source.read_bytes()).hexdigest())
        for field in ("private-method", "hidden-project", "never-open-this", self.trace):
            self.assertNotIn(field, json.dumps(result))

    def test_same_build_name_different_artifact_and_module(self):
        wrong = self.batch(artifactSha256="b" * 64) + self.batch(module="app")
        result = self.read(wrong)
        self.assertEqual((result["status"], result["mismatchedSpans"]), ("mismatch", 2))
        self.assertEqual(result["traces"], [])
        mixed = self.read(self.batch() + wrong)
        self.assertEqual((mixed["status"], mixed["matchedSpans"]), ("partial", 1))

    def test_missing_invalid_and_truncated_records(self):
        for text in ("", self.batch(start=None), self.batch(start=82),
                     self.batch(build=""), self.batch().rstrip(), "broken {\n"):
            self.assertEqual(self.read(text)["status"], "unresolved")
        result = self.read(self.batch() + self.batch(end=False) + "bad {\n")
        self.assertEqual((result["status"], result["rejectedBatches"]), ("partial", 2))

    def test_conflicting_span_intervals_are_excluded(self):
        result = self.read(self.batch() + self.batch(end=91))
        self.assertEqual((result["status"], result["conflictingSpans"]), ("unresolved", 1))
        self.assertEqual(result["traces"], [])

    def test_invalid_source_and_size_limit(self):
        self.source.write_text('{"buildIdentity": {}, "buildIdentity": {}}')
        with self.assertRaises(ValueError):
            self.read(self.batch())
        self.source.write_text(" " * 65537)
        with self.assertRaises(ValueError):
            self.read(self.batch())
