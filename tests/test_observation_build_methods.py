"""#7 Select exact method signatures per trace build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationBuildMethodsTest(unittest.TestCase):
    trace = dict(org="delta", environment="qa", service="reader", repository="records",
                 commit="abc", build="one", module="codec", method="parse(int)",
                 run="r", source="collector", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="2", schema_version="1", config="c")
    pairs = frozenset({("one", "parse(int)"), ("two", "parse(long)")})

    def test_same_source_excludes_crossed_overloads_and_preserves_analysis(self):
        traces = [self.trace, dict(self.trace, method="parse(long)"),
                  dict(self.trace, build="two"),
                  dict(self.trace, build="two", method="parse(long)")]
        history = [dict(traces[1], source="index")]
        baseline = lookup_observations(traces, history, organization="delta")
        self.assertEqual(baseline[1]["status"], "candidate")
        self.assertEqual([baseline[i]["status"] for i in (0, 3)], ["mismatch"] * 2)
        self.assertEqual(lookup_observations(
            traces, history, organization="delta", trace_build_methods=self.pairs,
            trace_source="collector"), [
                baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])

    def test_existing_filters_and_permissions_still_apply(self):
        for filters in (dict(run_grants=set()), dict(build="two"), dict(method="parse(long)"),
                        dict(trace_source_builds={("collector", "two")}),
                        dict(trace_source_methods={("collector", "parse(long)")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="delta", trace_build_methods=self.pairs,
                    **filters), [{"status": "restricted"}])

    def test_missing_or_malformed_fields_are_restricted(self):
        for key in ("build", "method"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="delta",
                trace_build_methods=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_pairs_restrict_all_and_valid_pair_keeps_empty_history(self):
        valid = ("one", "parse(int)")
        for pairs in (None, set(), [valid], {valid, ("two",)}, {valid, (" ", "parse(long)")},
                      {valid, ("two", 1)}, {("one", "parse")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="delta", trace_build_methods=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="delta", trace_build_methods={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
