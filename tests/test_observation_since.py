"""#7. A trace window must retain earlier static evidence."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationSinceTest(unittest.TestCase):
    def setUp(self):
        self.trace = dict(
            org="lab", environment="west", service="tiles", repository="atlas",
            commit="c2", build="b1", module="lib/maps", method="Map.draw()",
            run="r3", index_digest="d1", analyzer_version="v1", schema_version="v2",
            config="base", source="span/1", target_at="2", collected_at="3",
        )

    def test_only_traces_have_an_exclusive_lower_bound(self):
        traces = [dict(self.trace, known_at=t) for t in (3, 4, 5, 7, 8)]
        history = [dict(self.trace, known_at=t, source=f"index/{t}") for t in (1, 8)]
        results = lookup_observations(traces, history, organization="lab",
                                      trace_known_since=4, known_at=7)
        self.assertEqual([row["status"] for row in results],
                         ["no-snapshot", "no-snapshot", "candidate", "candidate", "no-snapshot"])
        self.assertEqual([check["known_at"] for check in results[2]["checks"]], [1])

    def test_invalid_bounds_after_visibility_check(self):
        for start, end in ((True, 5), (1.0, 5), (2, None), (0, True), (3, 3), (5, 4)):
            with self.subTest(start=start, end=end):
                results = lookup_observations(
                    [dict(self.trace, org="other"), self.trace], [], organization="lab",
                    trace_known_since=start, known_at=end,
                )
                self.assertEqual(results, [{"status": "restricted"},
                                           {"status": "unknown", "reason": "invalid-cutoff"}])

    def test_missing_time_stays_unknown(self):
        results = lookup_observations(
            [self.trace, dict(self.trace, known_at=True)], [], organization="lab",
            trace_known_since=0, known_at=4, check_trace_time=True,
        )
        self.assertEqual(results, [{"status": "unknown", "reason": "missing-trace-time"}] * 2)
