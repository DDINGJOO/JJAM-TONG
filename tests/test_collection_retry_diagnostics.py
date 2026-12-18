from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_collect import collect, diagnose_collection_retry


class CollectionRetryTest(unittest.TestCase):
    identity = dict(repository="synthetic-private", revision="rev", module="apps/ledger",
                    build="build-a", artifactSha256="b" * 64)

    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.source = root / "manifest"
        self.log = root / "records"
        self.baseline = root / "snapshot"
        self.source.write_text(json.dumps(dict(buildIdentity=self.identity)))
        self.log.write_text(self.batch("a"))
        self.original = self.document()
        self.pin = sha256(self.original).hexdigest()
        self.baseline.write_bytes(self.original)

    def document(self):
        return json.dumps(dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                               evidence=collect(self.source, self.log))).encode()

    def batch(self, trace, end=20, **changes):
        attributes = [
            dict(key="jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key),
                 value=dict(stringValue=value))
            for key, value in dict(self.identity, **changes).items()
        ]
        span = dict(traceId=trace * 32, spanId="f" * 16, name="synthetic-private",
                    startTimeUnixNano="10", endTimeUnixNano=str(end))
        return json.dumps(dict(resource=dict(attributes=attributes),
                               scopeSpans=[dict(spans=[span])])) + "\n"

    def check(self, expected, field=None, pin=None):
        before = self.baseline.read_bytes()
        result = diagnose_collection_retry(self.baseline, pin or self.pin, self.source, self.log)
        self.assertEqual(before, self.baseline.read_bytes())
        self.assertEqual((expected, field), (result["status"], result.get("input")))
        for private in (str(self.log.parent), "synthetic-private", "a" * 32):
            self.assertNotIn(private, json.dumps(result))
        return result

    def test_read_failure_then_new_candidate_preserves_original(self):
        self.check("unchanged")
        original_open = Path.open
        for path, field in ((self.source, "source"), (self.log, "requests")):
            def fail(target, *args, **kwargs):
                if target == path:
                    raise PermissionError("synthetic-private")
                return original_open(target, *args, **kwargs)

            with patch.object(Path, "open", fail):
                self.check("read-error", field)
        self.log.write_text(self.batch("a") + self.batch("c"))
        self.assertEqual(self.check("candidate")["added"], 1)
        self.assertEqual(self.original, self.baseline.read_bytes())

    def test_verify_baseline_before_using_new_inputs(self):
        self.check("invalid-input", "baseline", "0" * 64)
        self.baseline.write_bytes(self.original + b" ")
        self.check("invalid-input", "baseline")
        self.log.write_text(self.batch("a") + "{\n")
        partial = self.document()
        self.baseline.write_bytes(partial)
        self.check("incomplete-baseline", "baseline", sha256(partial).hexdigest())

    def test_identify_faulty_input(self):
        for text, status in (("", "empty"), ("{\n", "invalid-input"),
                             (self.batch("a") + "{\n", "partial"),
                             (self.batch("c", module="other"), "mismatch")):
            self.log.write_text(text)
            self.check(status, "requests")
        self.source.write_text("{}")
        self.check("invalid-input", "source")
        self.source.write_text(json.dumps(dict(buildIdentity=dict(self.identity, module="other"))))
        self.log.write_text(self.batch("a", module="other"))
        self.check("different-build", "source")

    def test_lost_or_changed_observations_block_candidate(self):
        self.log.write_text(self.batch("b") + self.batch("c"))
        self.assertEqual(self.check("review-required", "requests")["missing"], 1)
        self.log.write_text(self.batch("a", end=21) + self.batch("c"))
        self.assertEqual(self.check("review-required", "requests")["changed"], 1)
        self.log.write_text(self.batch("a") * 2)
        self.check("same-sample")


if __name__ == "__main__":
    unittest.main()
