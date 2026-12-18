"""#7 Select exact build and module pairs for execution traces."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationBuildModulesTest(unittest.TestCase):
    trace = dict(org="wave", environment="qa", service="sync", repository="tools",
                 commit="abc", build="v1", module="input", method="read(int)",
                 run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    pairs = frozenset({("v1", "input"), ("v2", "cache")})

    def test_crossed_pairs_excluded_without_filtering_analysis_history(self):
        traces = [self.trace, dict(self.trace, module="cache"),
                  dict(self.trace, build="v2"), dict(self.trace, build="v2", module="cache")]
        history = [dict(traces[1], source="index")]
        baseline = lookup_observations(traces, history, organization="wave")
        self.assertEqual([row["status"] for row in baseline],
                         ["mismatch", "candidate", "mismatch", "mismatch"])
        self.assertEqual(lookup_observations(
            traces, history, organization="wave", trace_build_modules=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])

    def test_intersects_existing_filters_and_access(self):
        for filters in (dict(build="v2"), dict(module="cache"), dict(run_grants=set()),
                        dict(trace_module_methods={("cache", "read(int)")}),
                        dict(trace_source_builds={("probe", "v2")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="wave",
                    trace_build_modules=self.pairs, **filters), [{"status": "restricted"}])

    def test_missing_or_malformed_fields(self):
        for key in ("build", "module"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="wave",
                trace_build_modules=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("v1", "input")
        for pairs in (None, set(), [valid], {valid, ("v2",)}, {valid, (" ", "cache")},
                      {valid, ("v2", 1)}, {("v1", "in")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="wave", trace_build_modules=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="wave", trace_build_modules={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
