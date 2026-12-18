"""#7 Filter both sides of an observation lookup before comparing history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationEnvironmentTest(unittest.TestCase):
    trace = dict(org="mill", environment="east", service="press", repository="paper",
                 commit="c", build="b", module="roll", method="Feed.start()",
                 run="a", index_digest="i", analyzer_version="1", schema_version="2",
                 config="base", source="span", target_at="1", collected_at="2", known_at=4)
    analysis = dict(trace, source="index")

    def test_same_build_and_missing_environment(self):
        other = dict(self.trace, environment="west")
        missing = self.trace.copy()
        del missing["environment"]
        traces = [self.trace, other, missing]
        rows = [self.analysis, dict(other, source="west-index"), dict(missing, source="unknown")]
        local, *hidden = lookup_observations(traces, iter(rows), organization="mill",
                                             environment="east")
        self.assertEqual(hidden, [{"status": "restricted"}] * 2)
        self.assertEqual([c["analysis"]["source"] for c in local["checks"]], ["index"])
        default = lookup_observations(traces, rows, organization="mill")
        self.assertEqual(len(default[0]["checks"]), 3)
        self.assertEqual([r["status"] for r in default], ["candidate", "candidate", "unknown"])

    def test_invalid_scope_is_restricted(self):
        for environment in (None, "", " ", False, 4):
            self.assertEqual(lookup_observations([self.trace], [self.analysis],
                                                 organization="mill", environment=environment),
                             [{"status": "restricted"}])

    def test_scope_precedes_time_checks(self):
        rows = [self.analysis, dict(self.analysis, environment=None, known_at=None),
                dict(self.analysis, known_at=5, index_digest="later")]
        traces = [self.trace, dict(self.trace, environment="west", known_at=None)]
        result, denied = lookup_observations(traces, rows, organization="mill",
                                             environment="east", known_at=4, check_trace_time=True)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual([c["known_at"] for c in result["checks"]], [4])
        self.assertEqual(denied, {"status": "restricted"})
