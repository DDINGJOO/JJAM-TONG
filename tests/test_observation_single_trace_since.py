"""#7. A single trace window retains earlier analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observation


class SingleTraceSinceTest(unittest.TestCase):
    trace = dict(org="lab", environment="east", service="print", repository="press",
                 commit="c1", build="b2", module="pages/core", method="Page.render()",
                 run="r2", index_digest="d", analyzer_version="1", schema_version="2",
                 config="draft", source="span", target_at="1", collected_at="2")

    def test_trace_bounds_retain_earlier_analysis(self):
        history = [dict(self.trace, known_at=t, source=f"index/{t}") for t in (1, 7)]
        for tick in (2, 3, 4, 6, 7):
            with self.subTest(tick=tick):
                result = lookup_observation(dict(self.trace, known_at=tick), history,
                                            trace_known_since=3, known_at=6)
                if tick in (4, 6):
                    self.assertEqual(result["status"], "candidate")
                    self.assertEqual([row["known_at"] for row in result["checks"]], [1])
                else:
                    self.assertEqual(result, {"status": "no-snapshot"})

    def test_grants_precede_validation_and_history_access(self):
        grants = {("lab", "east", "print", "press", "c1", "b2", "pages/core", "Page.render()", "r2")}
        trace = dict(self.trace, known_at=4)
        row = dict(self.trace, known_at=1)
        result = lookup_observation(trace, [row], run_grants=grants, trace_known_since=3, known_at=4)
        self.assertEqual(result["status"], "candidate")
        for start in (3, 4):
            history = iter([row])
            result = lookup_observation(trace, history, run_grants=set(),
                                        trace_known_since=start, known_at=4)
            self.assertEqual(result, {"status": "restricted"})
            self.assertIs(next(history), row)

    def test_missing_trace_time_and_invalid_bounds(self):
        for trace in (self.trace, dict(self.trace, known_at=True)):
            result = lookup_observation(trace, [], trace_known_since=0, known_at=4)
            self.assertEqual(result, {"status": "unknown", "reason": "missing-trace-time"})
        for start, end in ((False, 4), (1.0, 4), (2, None), (2, True), (4, 4), (5, 4)):
            with self.subTest(start=start, end=end):
                result = lookup_observation(self.trace, [], trace_known_since=start, known_at=end)
                self.assertEqual(result, {"status": "unknown", "reason": "invalid-cutoff"})
