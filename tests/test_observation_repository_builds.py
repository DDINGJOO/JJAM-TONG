"""#7 Select exact repository and build pairs on traces only."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRepositoryBuildsTest(unittest.TestCase):
    trace = dict(org="delta", environment="qa", service="queue", repository="core",
                 commit="c", build="12", module="tasks", method="poll()", run="r",
                 source="probe", target_at="1", collected_at="2", index_digest="i",
                 analyzer_version="2", schema_version="1", config="x")
    pairs = frozenset({("core", "12"), ("mirror", "34")})

    def test_crossed_pairs_are_restricted_without_filtering_history(self):
        traces = [dict(self.trace, repository=repo, build=build)
                  for repo in ("core", "mirror") for build in ("12", "34")]
        history = [dict(traces[1], source="index")]
        baseline = lookup_observations(traces, history, organization="delta")
        self.assertEqual([row["status"] for row in baseline],
                         ["mismatch", "candidate", "mismatch", "mismatch"])
        self.assertEqual(lookup_observations(
            traces, history, organization="delta", trace_repository_builds=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])

    def test_intersects_other_filters_and_grants(self):
        for filters in (dict(repository="mirror"), dict(build="34"), dict(run_grants=set()),
                        dict(trace_repository_commits={("core", "other")}),
                        dict(trace_commit_builds={("c", "34")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="delta",
                    trace_repository_builds=self.pairs, **filters), [{"status": "restricted"}])

    def test_missing_or_malformed_fields_and_empty_history(self):
        traces = [self.trace]
        for key in ("repository", "build"):
            missing = self.trace.copy()
            del missing[key]
            traces.extend([missing, dict(self.trace, **{key: []})])
        rows = lookup_observations(traces, [], organization="delta",
                                   trace_repository_builds={("core", "12")})
        self.assertEqual(rows[0]["status"], "no-snapshot")
        self.assertEqual(rows[1:], [{"status": "restricted"}] * 4)

    def test_malformed_selection_rejects_even_valid_members(self):
        valid = ("core", "12")
        for pairs in (None, set(), [valid], {valid, ("mirror",)}, {valid, (" ", "34")},
                      {valid, ("mirror", 34)}, {("core", "1")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="delta", trace_repository_builds=pairs),
                    [{"status": "restricted"}])
