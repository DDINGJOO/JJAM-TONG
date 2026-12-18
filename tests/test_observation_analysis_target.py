"""#7 BDD-VER-001/003 Select analysis targets independently of trace time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationAnalysisTargetTest(unittest.TestCase):
    trace = dict(org="lake", environment="dev", service="forecast", repository="wind",
                 commit="c", build="b", module="lib/model", method="Wind.predict()",
                 run="R", index_digest="d", analyzer_version="v1", schema_version="2",
                 config="base", source="span", target_at="20", collected_at="21")
    analysis = dict(trace, source="index", target_at="10", collected_at="12")

    def lookup(self, history, target="10", **options):
        result, = lookup_observations([self.trace], history, organization="lake",
                                      analysis_target_at=target, **options)
        return result

    def test_target_selects_history_before_conflict_detection(self):
        history = [dict(self.analysis, target_at="20"), self.analysis]
        default, = lookup_observations([self.trace], history, organization="lake")
        self.assertEqual(default["status"], "conflict")
        result = self.lookup(iter(history), trace_target_at="20")
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["candidates"], [self.analysis])
        self.assertEqual(len(result["checks"]), 1)

    def test_missing_and_inexact_targets_do_not_match(self):
        missing = self.analysis.copy()
        del missing["target_at"]
        self.assertEqual(self.lookup([missing])["status"], "no-snapshot")
        for target in (None, "", " ", 10, False, "10 ", "12", "20"):
            with self.subTest(target=target):
                result = self.lookup([missing, self.analysis], target)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

    def test_build_and_grant_boundaries(self):
        history = [dict(self.analysis, build="old")]
        self.assertEqual(self.lookup(history)["status"], "mismatch")
        grants = {("lake", "dev", "forecast", "wind", "c", "b", "lib/model", "Wind.predict()", "R")}
        self.assertEqual(self.lookup(history, run_grants=grants)["status"], "no-snapshot")
        self.assertEqual(self.lookup(None, run_grants=set()), {"status": "restricted"})

    def test_known_at_is_independent_of_target(self):
        history = [dict(self.analysis, target_at="other"), dict(self.analysis, known_at=5)]
        self.assertEqual(self.lookup(history, known_at=4)["status"], "no-snapshot")
        self.assertEqual(self.lookup(history, known_at=5)["status"], "candidate")
        result = self.lookup([self.analysis], known_at=5)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "missing-analysis-time")
