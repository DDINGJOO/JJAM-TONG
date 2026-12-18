"""#7. Only an explicitly pinned analysis can supply a static candidate."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_observation


class ObservationEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.trace = dict(
            org="lab", environment="east", service="audio", repository="media",
            commit="abc", build="b1", module="lib/decoder", method="Decoder.read(int)",
            run="r1", index_digest="d1", analyzer_version="v2", schema_version="v1",
            config="full", source="span/5", target_at="10", collected_at="11",
            branch="main", version="1.0",
        )
        self.analysis = dict(self.trace, source="index/1", target_at="7", collected_at="9")

    def test_reanalysis_does_not_replace_the_requested_run(self):
        newer = dict(self.analysis, run="r2", config="fast", index_digest="d2")
        result = compare_observation(self.trace, newer)
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(result["differences"], ["run", "index_digest", "config"])
        self.assertEqual(result["trace"]["run"], "r1")
        self.assertEqual(result["analysis"]["run"], "r2")
        match = compare_observation(self.trace, self.analysis)
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["trace"]["source"], "span/5")
        self.assertEqual(match["analysis"]["collected_at"], "9")

    def test_each_identifier_matters_even_on_the_same_branch_and_version(self):
        for key in ("org", "environment", "service", "repository", "commit", "build",
                    "module", "method", "run", "index_digest", "analyzer_version",
                    "schema_version", "config"):
            with self.subTest(key=key):
                other = {**self.analysis, key: "other"}
                result = compare_observation(self.trace, other)
                self.assertEqual(result["status"], "mismatch")
                self.assertEqual(result["differences"], [key])

    def test_missing_evidence_never_acts_as_a_wildcard(self):
        self.assertEqual(compare_observation(self.trace, None)["status"], "unknown")
        for key in ("module", "build", "run", "source", "target_at", "collected_at"):
            with self.subTest(key=key):
                trace = self.trace.copy()
                del trace[key]
                result = compare_observation(trace, {**self.analysis, key: "  "})
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(result["missing"], {"trace": [key], "analysis": [key]})

    def test_known_conflict_and_missing_provenance_are_both_visible(self):
        result = compare_observation(self.trace, dict(self.analysis, build="b2", source=None))
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(result["differences"], ["build"])
        self.assertEqual(result["missing"]["analysis"], ["source"])
