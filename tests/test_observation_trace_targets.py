"""#7 Select trace source and target time as a pair."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceTargetsTest(unittest.TestCase):
    scope = dict(org="port", environment="qa", service="cargo", repository="ships",
                 commit="a", build="b", module="dock", method="Load.start()")
    trace = dict(scope, run="r", source="pier", target_at="1", collected_at="7",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    analysis = dict(trace, source="index", target_at="0")
    pairs = frozenset({("pier", "1"), ("bay", "2")})

    def test_crossed_pairs_restricted_and_history_independent(self):
        traces = [self.trace, dict(self.trace, target_at="2"), dict(self.trace, source="bay"),
                  dict(self.trace, source="bay", target_at="2", build="other")]
        match, first, second, mismatch = lookup_observations(
            traces, [self.analysis, self.trace], organization="port",
            trace_source_targets=self.pairs, analysis_source_targets={("index", "0")})
        self.assertEqual(match["status"], "candidate")
        self.assertEqual(match["candidates"], [self.analysis])
        self.assertEqual([first, second], [{"status": "restricted"}] * 2)
        self.assertEqual(mismatch["status"], "mismatch")
        self.assertEqual(mismatch["checks"][0]["differences"], ["build"])

    def test_existing_filters_intersect(self):
        for filters in (dict(trace_source="bay"), dict(trace_sources={"bay"}),
                        dict(trace_target_at="2"), dict(trace_collected_at="8")):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="port", trace_source_targets=self.pairs,
                    **filters), [{"status": "restricted"}])

    def test_missing_fields_and_ungranted_run_restrict_before_history(self):
        missing = self.trace.copy()
        del missing["target_at"]
        traces = [missing, dict(self.trace, source=[]), dict(self.trace, target_at={}),
                  dict(self.trace, run="other")]
        self.assertEqual(lookup_observations(
            traces, None, organization="port", trace_source_targets=set(self.pairs),
            run_grants={tuple(self.scope.values()) + ("r",)}), [{"status": "restricted"}] * 4)

    def test_invalid_pairs_restrict_entire_selection(self):
        valid = ("pier", "1")
        for pairs in (None, valid, [valid], set(), {valid, "ab"}, {valid, ("bay",)},
                      {valid, ("bay", " ")}, {valid, (1, "2")}, {("Pier", "1")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="port", trace_source_targets=pairs),
                    [{"status": "restricted"}])
