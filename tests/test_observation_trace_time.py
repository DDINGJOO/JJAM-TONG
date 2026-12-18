"""#7 Historical trace visibility precedes analysis matching."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceTimeTest(unittest.TestCase):
    trace = dict(org="atelier", environment="qa", service="loom", repository="patterns",
                 commit="c", build="b", module="thread", method="Warp.align()",
                 run="a", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2")
    analysis = dict(trace, source="index", known_at=4)

    def lookup(self, traces, rows, cutoff=4):
        return lookup_observations(traces, iter(rows), organization="atelier",
                                   known_at=cutoff, check_trace_time=True)

    def test_trace_and_analysis_must_both_be_known(self):
        early = dict(self.trace, known_at=3)
        boundary = dict(self.trace, known_at=4)
        late = dict(self.trace, known_at=5)
        rows = [self.analysis, dict(self.analysis, known_at=5, index_digest="later")]
        self.assertEqual(self.lookup([early], rows, 3)[0]["status"], "no-snapshot")
        current, hidden = self.lookup([boundary, late], rows)
        self.assertEqual(current["status"], "candidate")
        self.assertEqual([c["known_at"] for c in current["checks"]], [4])
        self.assertEqual(hidden, {"status": "no-snapshot"})
        self.assertEqual(self.lookup([late], rows, 5)[0]["status"], "conflict")
        default = lookup_observations([late], rows, organization="atelier", known_at=4)
        self.assertEqual(default[0]["status"], "candidate")

    def test_unknown_times_and_foreign_traces_reveal_no_payload(self):
        foreign = dict(self.trace, org="remote")
        traces = [self.trace, dict(self.trace, known_at=True), dict(self.trace, known_at="3")]
        self.assertEqual(self.lookup(traces + [foreign], [self.analysis]),
                         [{"status": "unknown", "reason": "missing-trace-time"}] * 3
                         + [{"status": "restricted"}])
        for cutoff in (None, False, "4"):
            self.assertEqual(self.lookup([foreign, self.trace], [self.analysis], cutoff),
                             [{"status": "restricted"},
                              {"status": "unknown", "reason": "invalid-cutoff"}])
