"""#7 Select repositories per trace source when commit and build names repeat."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourceRepositoriesTest(unittest.TestCase):
    trace = dict(org="lab", environment="qa", service="atlas", repository="maps",
                 commit="abc", build="daily", module="tiles", method="Grid.load()",
                 run="r", source="east", target_at="2", collected_at="5",
                 index_digest="i", analyzer_version="1", schema_version="2", config="c")
    pairs = frozenset({("east", "maps"), ("west", "roads")})

    def test_crossed_pairs_and_independent_analysis_source(self):
        traces = [self.trace, dict(self.trace, repository="roads"),
                  dict(self.trace, source="west"), dict(self.trace, source="west", repository="roads")]
        analysis = dict(self.trace, source="index")
        first, crossed, swapped, last = lookup_observations(
            traces, [analysis], organization="lab", trace_source_repositories=self.pairs)
        self.assertEqual(first["candidates"], [analysis])
        self.assertEqual([crossed, swapped], [{"status": "restricted"}] * 2)
        self.assertEqual(last["status"], "mismatch")
        self.assertEqual(last["checks"][0]["differences"], ["repository"])

    def test_grants_filters_and_missing_fields(self):
        for filters in (dict(run_grants=set()), dict(repository="roads"), dict(trace_sources={"west"}),
                        dict(trace_source_commits={("west", "abc")}),
                        dict(trace_source_builds={("west", "daily")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_repositories=self.pairs,
                    **filters), [{"status": "restricted"}])
        for field in ("source", "repository"):
            missing = self.trace.copy()
            del missing[field]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{field: []})], [], organization="lab",
                trace_source_repositories=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("east", "maps")
        for pairs in (None, set(), [valid], {valid, ("west",)}, {valid, ("west", " ")},
                      {valid, (1, "roads")}, {("east", "Maps")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_repositories=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="lab", trace_source_repositories={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
