"""#7 Keep each trace commit paired with its selected build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationCommitBuildsTest(unittest.TestCase):
    trace = dict(org="bay", environment="qa", service="route", repository="maps",
                 commit="c1", build="b1", module="geo", method="plot()",
                 run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="2", schema_version="1", config="x")
    pairs = frozenset({("c1", "b1"), ("c2", "b2")})

    def test_exact_trace_pairs_preserve_analysis_history(self):
        traces = [self.trace, dict(self.trace, build="b2"), dict(self.trace, commit="c2"),
                  dict(self.trace, commit="c2", build="b2")]
        history = [dict(row, source="index") for row in traces[:2]]
        baseline = lookup_observations(traces, history, organization="bay")
        self.assertEqual([row["status"] for row in baseline],
                         ["candidate", "candidate", "mismatch", "mismatch"])
        self.assertEqual(lookup_observations(
            traces, history, organization="bay", trace_commit_builds=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])

    def test_intersects_filters_and_grants(self):
        for filters in (dict(commit="c2"), dict(build="b2"), dict(run_grants=set()),
                        dict(trace_source_commits={("probe", "c2")}),
                        dict(trace_build_modules={("b2", "geo")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="bay",
                    trace_commit_builds=self.pairs, **filters), [{"status": "restricted"}])

    def test_missing_or_malformed_identity(self):
        for key in ("commit", "build"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="bay",
                trace_commit_builds=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("c1", "b1")
        for pairs in (None, set(), [valid], {valid, ("c2",)}, {valid, (" ", "b2")},
                      {valid, ("c2", 2)}, {("c1", "b")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="bay", trace_commit_builds=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="bay", trace_commit_builds={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
