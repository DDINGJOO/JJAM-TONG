"""#7 Select trace commits by source when build names repeat."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourceCommitsTest(unittest.TestCase):
    trace = dict(org="lab", environment="qa", service="tide", repository="charts",
                 commit="a", build="nightly", module="level", method="Gauge.read()",
                 run="r", source="pier", target_at="2", collected_at="5",
                 index_digest="i", analyzer_version="1", schema_version="2", config="c")
    pairs = frozenset({("pier", "a"), ("deck", "b")})

    def test_same_build_crossed_pairs_and_independent_analysis_source(self):
        traces = [self.trace, dict(self.trace, commit="b"), dict(self.trace, source="deck"),
                  dict(self.trace, source="deck", commit="b")]
        analysis = dict(self.trace, source="index")
        left, crossed, swapped, right = lookup_observations(
            traces, [analysis], organization="lab", trace_source_commits=self.pairs)
        self.assertEqual(left["status"], "candidate")
        self.assertEqual(left["candidates"], [analysis])
        self.assertEqual([crossed, swapped], [{"status": "restricted"}] * 2)
        self.assertEqual(right["status"], "mismatch")
        self.assertEqual(right["checks"][0]["differences"], ["commit"])

    def test_permissions_filters_and_missing_fields(self):
        for filters in (dict(run_grants=set()), dict(commit="b"), dict(trace_sources={"deck"}),
                        dict(trace_source_builds={("deck", "nightly")})):
            self.assertEqual(lookup_observations(
                [self.trace], [], organization="lab", trace_source_commits=self.pairs,
                **filters), [{"status": "restricted"}])
        for key in ("source", "commit"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="lab",
                trace_source_commits=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("pier", "a")
        for pairs in (None, set(), [valid], {valid, ("deck",)}, {valid, ("deck", " ")},
                      {valid, (1, "b")}, {("pier", "A")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_commits=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="lab", trace_source_commits={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
