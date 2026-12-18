"""#7. Apply the analysis window independently of single trace visibility."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleAnalysisSinceTest(unittest.TestCase):
    trace = dict(org="lab", environment="west", service="audio", repository="studio",
                 commit="c1", build="b1", module="mix/core", method="Track.play()",
                 run="r1", index_digest="d", analyzer_version="1", schema_version="2",
                 config="mono", source="span", target_at="1", collected_at="2")

    def test_only_upper_endpoint_contributes_without_dating_the_trace(self):
        history = [dict(self.trace, known_at=t, source=f"index/{t}") for t in (0, 4, 5)]
        result = lookup_observation(self.trace, history, analysis_known_since=0, known_at=4)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([check["known_at"] for check in result["checks"]], [4])

    def test_revocation_precedes_window_validation_and_history_access(self):
        grants = {("lab", "west", "audio", "studio", "c1", "b1", "mix/core", "Track.play()", "r1")}
        row = dict(self.trace, known_at=4)
        result = lookup_observation(self.trace, [row], run_grants=grants,
                                    analysis_known_since=3, known_at=4)
        self.assertEqual(result["status"], "candidate")
        grants.clear()
        for start in (3, 4):
            history = iter([row])
            denied = lookup_observation(self.trace, history, run_grants=grants,
                                        analysis_known_since=start, known_at=4)
            self.assertEqual(denied, {"status": "restricted"})
            self.assertIs(next(history), row)

    def test_invalid_analysis_window(self):
        for start, end in ((False, 4), (2, None), (2, True), (4, 4), (5, 4)):
            with self.subTest(start=start, end=end):
                result = lookup_observation(self.trace, [], analysis_known_since=start, known_at=end)
                self.assertEqual(result, {"status": "unknown", "reason": "invalid-cutoff"})
