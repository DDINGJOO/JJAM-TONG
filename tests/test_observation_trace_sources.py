"""#7 Select multiple trace sources independently of analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourcesTest(unittest.TestCase):
    scope = dict(org="press", environment="qa", service="layout", repository="pages",
                 commit="c", build="b", module="print/core", method="Page.draw()")
    trace = dict(scope, run="r", source="east", index_digest="i", analyzer_version="2",
                 schema_version="1", config="base", target_at="3", collected_at="4")
    analysis = dict(trace, source="index")

    def test_trace_selection_preserves_analysis_filter_and_build_mismatch(self):
        traces = [self.trace, dict(self.trace, source="west", build="old"),
                  dict(self.trace, source="index")]
        history = [self.analysis, dict(self.analysis, source="east")]
        match, other, denied = lookup_observations(
            traces, iter(history), organization="press", trace_sources={"east", "west"},
            analysis_source="index")
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["candidates"], [self.analysis])
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual(other["checks"][0]["differences"], ["build"])
        self.assertEqual(denied, {"status": "restricted"})

    def test_intersection_and_empty_history(self):
        options = dict(organization="press", trace_sources=frozenset({"east", "west"}))
        traces = [self.trace, dict(self.trace, source="west"), dict(self.trace, source="north")]
        first, selected, last = lookup_observations(traces, [], trace_source="west", **options)
        self.assertEqual(selected["status"], "no-snapshot")
        self.assertEqual([first, last], [{"status": "restricted"}] * 2)
        self.assertEqual(lookup_observations(traces, [], trace_source="north", **options),
                         [{"status": "restricted"}] * 3)

    def test_invalid_filters_and_missing_or_malformed_sources_restrict(self):
        for sources in (None, "east", ["east"], set(), {"east", " "}, {"east", 1}, {"East"}):
            with self.subTest(sources=sources):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="press", trace_sources=sources),
                    [{"status": "restricted"}])
        missing = self.trace.copy()
        del missing["source"]
        self.assertEqual(lookup_observations(
            [missing, dict(self.trace, source=[])], [], organization="press",
            trace_sources={"east"}), [{"status": "restricted"}] * 2)

    def test_grants_and_source_selection_precede_cutoff_errors(self):
        grants = {tuple(self.scope.values()) + ("r",)}
        options = dict(organization="press", run_grants=grants, trace_sources={"east"},
                       check_trace_time=True)
        self.assertEqual(lookup_observations(
            [self.trace, dict(self.trace, source="west")], None, **options),
            [{"status": "unknown", "reason": "invalid-cutoff"}, {"status": "restricted"}])
        grants.clear()
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])
