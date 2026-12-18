"""#7 BDD-VER-001/003 Select analysis collections independently of trace time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationAnalysisCollectedTest(unittest.TestCase):
    trace = dict(org="bay", environment="qa", service="tide", repository="sea",
                 commit="c", build="b", module="core", method="Gauge.read()",
                 run="R", index_digest="d", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="30", collected_at="31")
    analysis = dict(trace, source="index", target_at="10", collected_at="12")

    def lookup(self, history, collected="12", **options):
        result, = lookup_observations([self.trace], history, organization="bay",
                                      analysis_collected_at=collected, **options)
        return result

    def test_same_target_different_collections(self):
        history = [dict(self.analysis, collected_at="31"), self.analysis]
        default, = lookup_observations([self.trace], history, organization="bay")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(history), trace_collected_at="31", analysis_target_at="10")
        self.assertEqual(result["candidates"], [self.analysis])
        self.assertEqual(len(result["checks"]), 1)
        self.assertEqual(self.lookup(history, trace_collected_at="12"), {"status": "restricted"})

    def test_missing_or_invalid_collection(self):
        missing = self.analysis.copy()
        del missing["collected_at"]
        self.assertEqual(self.lookup([missing])["status"], "no-snapshot")
        for value in (None, "", " ", 12, False, "12 ", "10"):
            with self.subTest(value=value):
                self.assertEqual(self.lookup([missing, self.analysis], value)["status"], "no-snapshot")

    def test_current_grants(self):
        grants = {("bay", "qa", "tide", "sea", "c", "b", "core", "Gauge.read()", "R")}
        result = self.lookup([dict(self.analysis, run="other")], run_grants=grants)
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})

    def test_known_at_still_controls_visibility(self):
        history = [dict(self.analysis, collected_at="11"), dict(self.analysis, known_at=5)]
        self.assertEqual(self.lookup(history, known_at=4)["status"], "no-snapshot")
        self.assertEqual(self.lookup(history, known_at=5)["status"], "candidate")
        self.assertEqual(self.lookup([self.analysis], known_at=5)["reason"], "missing-analysis-time")
