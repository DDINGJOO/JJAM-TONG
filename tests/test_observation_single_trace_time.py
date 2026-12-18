"""#7. Check when a single trace became known before matching analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleObservationTraceTimeTest(unittest.TestCase):
    trace = dict(org="studio", environment="qa", service="audio", repository="mix",
                 commit="c", build="b", module="output", method="Track.play()",
                 run="r", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    analysis = dict(trace, source="index", known_at=3)

    def test_trace_boundary_and_default_query(self):
        trace = dict(self.trace, known_at=4)
        rows = [self.analysis, dict(self.analysis, known_at=5, config="new")]
        self.assertEqual(lookup_observation(trace, rows, known_at=3)["status"], "candidate")
        self.assertEqual(lookup_observation(trace, rows, known_at=3, check_trace_time=True),
                         {"status": "no-snapshot"})
        for cutoff, expected in ((4, "candidate"), (5, "conflict")):
            result = lookup_observation(trace, iter(rows), known_at=cutoff, check_trace_time=True)
            self.assertEqual(result["status"], expected)

    def test_missing_or_invalid_times_return_only_the_reason(self):
        for trace in (self.trace, dict(self.trace, known_at=True), dict(self.trace, known_at="3")):
            self.assertEqual(lookup_observation(trace, [self.analysis], known_at=3,
                                                check_trace_time=True),
                             {"status": "unknown", "reason": "missing-trace-time"})
        for cutoff in (None, False, "3"):
            self.assertEqual(lookup_observation(self.trace, [self.analysis], known_at=cutoff,
                                                check_trace_time=True),
                             {"status": "unknown", "reason": "invalid-cutoff"})

    def test_revocation_precedes_trace_time_and_history_access(self):
        grants = {("studio", "qa", "audio", "mix", "c", "b", "output", "Track.play()", "r")}
        trace = dict(self.trace, known_at=4)
        history = iter([self.analysis])
        options = dict(run_grants=grants, known_at=3, check_trace_time=True)
        self.assertEqual(lookup_observation(trace, history, **options), {"status": "no-snapshot"})
        grants.clear()
        self.assertEqual(lookup_observation(trace, history, **options), {"status": "restricted"})
        self.assertIs(next(history), self.analysis)
