"""#7 Select method signatures independently for modules in one build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationModuleMethodsTest(unittest.TestCase):
    trace = dict(org="wave", environment="qa", service="sync", repository="tools",
                 commit="abc", build="b", module="input", method="read(int)",
                 run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    pairs = frozenset({("input", "read(int)"), ("cache", "read(long)")})

    def test_crossed_methods_restrict_traces_but_keep_analysis_history(self):
        traces = [self.trace, dict(self.trace, method="read(long)"),
                  dict(self.trace, module="cache"),
                  dict(self.trace, module="cache", method="read(long)")]
        history = [dict(traces[1], source="index")]
        baseline = lookup_observations(traces, history, organization="wave")
        self.assertEqual([row["status"] for row in baseline],
                         ["mismatch", "candidate", "mismatch", "mismatch"])
        self.assertEqual(lookup_observations(
            traces, history, organization="wave", build="b", trace_module_methods=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])

    def test_existing_filters_and_grants_intersect(self):
        for filters in (dict(module="cache"), dict(method="read(long)"),
                        dict(trace_build_methods={("b", "read(long)")}),
                        dict(trace_source_modules={("probe", "cache")}), dict(run_grants=set())):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="wave",
                    trace_module_methods=self.pairs, **filters), [{"status": "restricted"}])

    def test_missing_and_malformed_trace_fields(self):
        for key in ("module", "method"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="wave",
                trace_module_methods=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("input", "read(int)")
        for pairs in (None, set(), [valid], {valid, ("cache",)}, {valid, (" ", "read()")},
                      {valid, ("cache", 1)}, {("input", "read")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="wave", trace_module_methods=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="wave", trace_module_methods={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
