"""#7. Limit static evidence independently of trace visibility."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationAnalysisSinceTest(unittest.TestCase):
    def setUp(self):
        self.trace = dict(
            org="lab", environment="east", service="print", repository="press",
            commit="c1", build="b2", module="lib/layout", method="Page.fit()",
            run="r1", index_digest="d2", analyzer_version="v1", schema_version="v3",
            config="wide", source="span/1", target_at="1", collected_at="2",
        )

    def test_only_in_window_analyses_contribute_to_conflicts_and_candidates(self):
        history = [dict(self.trace, known_at=t, source=f"index/{t}") for t in (2, 3, 7)]
        history.extend(dict(self.trace, known_at=t, source="index/current") for t in (4, 6))
        result, = lookup_observations([self.trace], history, organization="lab",
                                      analysis_known_since=3, known_at=6)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([row["known_at"] for row in result["checks"]], [4, 6])
        self.assertEqual(result["conflicts"], [])

    def test_windows_can_have_different_lower_bounds(self):
        traces = [dict(self.trace, known_at=t) for t in (4, 5)]
        results = lookup_observations(
            traces, [dict(self.trace, known_at=3)], organization="lab",
            analysis_known_since=2, trace_known_since=4, known_at=6,
        )
        self.assertEqual([row["status"] for row in results], ["no-snapshot", "candidate"])

    def test_undated_same_run_prevents_a_candidate(self):
        for undated in (self.trace, dict(self.trace, known_at=True)):
            result, = lookup_observations(
                [self.trace], [undated, dict(self.trace, known_at=5)],
                organization="lab", analysis_known_since=2, known_at=6,
            )
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["reason"], "missing-analysis-time")
            self.assertEqual(result["candidates"], [])

    def test_other_build_and_ungranted_run_cannot_fill_a_gap(self):
        other = dict(self.trace, build="b3")
        denied = dict(self.trace, run="r2", known_at=5)
        grants = {("lab", "east", "print", "press", "c1", build, "lib/layout",
                   "Page.fit()", "r1") for build in ("b2", "b3")}
        result, restricted = lookup_observations(
            [self.trace, denied], [dict(self.trace, known_at=2), other,
                                   dict(other, known_at=5), denied],
            organization="lab", analysis_known_since=2, known_at=6, run_grants=grants,
        )
        self.assertEqual(result["status"], "no-snapshot")
        self.assertEqual(result["checks"], [])
        self.assertEqual(restricted, {"status": "restricted"})

    def test_invalid_bounds_after_visibility_check(self):
        for start, end in ((True, 5), (1.0, 5), (2, None), (0, True), (3, 3), (5, 4)):
            with self.subTest(start=start, end=end):
                results = lookup_observations(
                    [dict(self.trace, org="other"), self.trace], [], organization="lab",
                    analysis_known_since=start, known_at=end,
                )
                self.assertEqual(results, [{"status": "restricted"},
                                           {"status": "unknown", "reason": "invalid-cutoff"}])
