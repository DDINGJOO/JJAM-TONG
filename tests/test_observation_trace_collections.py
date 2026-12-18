"""#7 Distinguish repeated trace collections at the same target time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceCollectionsTest(unittest.TestCase):
    scope = dict(org="lab", environment="qa", service="wind", repository="sensors",
                 commit="a", build="b", module="meter", method="Read.sample()")
    trace = dict(scope, run="r", source="east", target_at="1", collected_at="4",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    analysis = dict(trace, source="index", target_at="0", collected_at="3")
    pairs = frozenset({("east", "4"), ("west", "6")})

    def test_same_target_crossed_collections_and_independent_history(self):
        traces = [self.trace, dict(self.trace, collected_at="6"), dict(self.trace, source="west"),
                  dict(self.trace, source="west", collected_at="6", build="other")]
        match, first, second, mismatch = lookup_observations(
            traces, [self.analysis, self.trace], organization="lab",
            trace_source_collections=self.pairs, trace_target_at="1", analysis_collected_at="3")
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["candidates"], [self.analysis])
        self.assertEqual([first, second], [{"status": "restricted"}] * 2)
        self.assertEqual(mismatch["status"], "mismatch")
        self.assertEqual(mismatch["checks"][0]["differences"], ["build"])

    def test_filter_intersections(self):
        for filters in (dict(trace_source="west"), dict(trace_sources={"west"}),
                        dict(trace_target_at="2"), dict(trace_collected_at="6"),
                        dict(trace_source_targets={("east", "2"), ("west", "1")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_collections=self.pairs,
                    **filters), [{"status": "restricted"}])

    def test_missing_fields_and_denied_runs_before_history(self):
        missing = self.trace.copy()
        del missing["collected_at"]
        traces = [missing, dict(self.trace, source=[]), dict(self.trace, collected_at={}),
                  dict(self.trace, run="other"), dict(self.trace, collected_at="6")]
        self.assertEqual(lookup_observations(
            traces, None, organization="lab", trace_source_collections=set(self.pairs),
            run_grants={tuple(self.scope.values()) + ("r",)}), [{"status": "restricted"}] * 5)

    def test_invalid_pairs_restrict_entire_selection(self):
        valid = ("east", "4")
        for pairs in (None, valid, [valid], set(), {valid, "ab"}, {valid, ("west",)},
                      {valid, ("west", " ")}, {valid, (1, "6")}, {("East", "4")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_collections=pairs),
                    [{"status": "restricted"}])
