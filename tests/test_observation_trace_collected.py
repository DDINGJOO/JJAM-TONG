"""#7 Select a trace collection independently of analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceCollectedTest(unittest.TestCase):
    trace = dict(org="lab", environment="dev", service="relay", repository="mesh",
                 commit="c", build="b", module="io", method="Relay.send()",
                 run="A", index_digest="i", analyzer_version="v1", schema_version="1",
                 config="base", source="span", target_at="04", collected_at="09")
    analysis = dict(trace, source="index", target_at="01", collected_at="02")

    def test_same_target_distinct_collections_keep_history(self):
        traces = [dict(self.trace, collected_at="9"), self.trace, dict(self.trace, target_at="05")]
        history = [self.analysis, dict(self.analysis, build="other")]
        other, selected, later = lookup_observations(
            traces, iter(history), organization="lab", trace_target_at="04",
            trace_source="span", trace_collected_at="09")
        self.assertEqual([other, later], [{"status": "restricted"}] * 2)
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(selected["candidates"], [self.analysis])
        self.assertEqual(selected["checks"][1]["differences"], ["build"])

    def test_missing_or_invalid_collection(self):
        missing = self.trace.copy()
        del missing["collected_at"]
        for value in (None, "", " ", False, 9, "09 ", "04"):
            with self.subTest(value=value):
                self.assertEqual(lookup_observations(
                    [self.trace, missing], [], organization="lab", trace_collected_at=value),
                    [{"status": "restricted"}] * 2)
        self.assertEqual(lookup_observations(
            [missing], [self.analysis], organization="lab", trace_collected_at="09"),
            [{"status": "restricted"}])
        result, = lookup_observations([missing], [self.analysis], organization="lab")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["missing_trace"], ["collected_at"])
        self.assertEqual(result["candidates"], [])

    def test_known_time_window_and_current_grants(self):
        grants = {("lab", "dev", "relay", "mesh", "c", "b", "io", "Relay.send()", "A")}
        options = dict(organization="lab", trace_collected_at="09", known_at=6,
                       trace_known_since=4, run_grants=grants)
        traces = [dict(self.trace, known_at=tick) for tick in (4, 6, 7)]
        history = [dict(self.analysis, known_at=2), dict(self.analysis, known_at=3, run="B")]
        before, selected, after = lookup_observations(traces, history, **options)
        self.assertEqual([before, after], [{"status": "no-snapshot"}] * 2)
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual([check["known_at"] for check in selected["checks"]], [2])
        grants.clear()
        self.assertEqual(lookup_observations(traces, None, **options),
                         [{"status": "restricted"}] * 3)
