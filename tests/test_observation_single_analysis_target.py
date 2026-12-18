"""#7. Select single-observation history by analysis target time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleAnalysisTargetTest(unittest.TestCase):
    trace = dict(org="loom", environment="qa", service="dye", repository="cloth",
                 commit="c3", build="b3", module="lib/colors", method="Tone.mix()",
                 run="R", index_digest="d", analyzer_version="2", schema_version="1",
                 config="base", source="span", target_at="20", collected_at="21")
    analysis = dict(trace, source="index", target_at="10", collected_at="12")

    def test_target_selects_history_before_conflicts_and_preserves_trace(self):
        history = [dict(self.analysis, target_at="20"), self.analysis]
        self.assertEqual(lookup_observation(self.trace, history)["status"], "conflict")
        result = lookup_observation(self.trace, iter(history), analysis_target_at="10")
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["trace"]["target_at"], "20")
        self.assertEqual(result["candidates"], [self.analysis])

    def test_missing_invalid_and_inexact_targets_do_not_match(self):
        missing = self.analysis.copy()
        del missing["target_at"]
        for target in ("10", None, " ", 10, False, "10 ", "12", "20"):
            with self.subTest(target=target):
                history = [missing] if target == "10" else [missing, self.analysis]
                result = lookup_observation(self.trace, history, analysis_target_at=target)
                self.assertEqual(result["status"], "no-snapshot")
                self.assertEqual(result["checks"], [])

    def test_target_intersects_source_and_inclusive_cutoff(self):
        history = [dict(self.analysis, known_at=4), dict(self.analysis, known_at=5),
                   dict(self.analysis, known_at=3, source="archive"),
                   dict(self.analysis, target_at="other")]
        result = lookup_observation(self.trace, history, analysis_target_at="10",
                                    analysis_source="index", known_at=4)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["known_at"] for check in result["checks"]], [4])

    def test_target_respects_build_and_current_grants(self):
        history = [dict(self.analysis, build="prior"), dict(self.analysis, target_at="20")]
        result = lookup_observation(self.trace, history, analysis_target_at="10")
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(result["checks"][0]["differences"], ["build"])
        grants = {("loom", "qa", "dye", "cloth", "c3", "b3", "lib/colors", "Tone.mix()", "R")}
        result = lookup_observation(self.trace, history, analysis_target_at="10", run_grants=grants)
        self.assertEqual(result["status"], "no-snapshot")
        denied = lookup_observation(self.trace, None, analysis_target_at="10", run_grants=set())
        self.assertEqual(denied, {"status": "restricted"})
