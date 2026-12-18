"""#7 Select exact repository and commit pairs on traces only."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRepositoryCommitsTest(unittest.TestCase):
    trace = dict(org="atlas", environment="qa", service="search", repository="north",
                 commit="a1", build="b", module="index", method="find()", run="r",
                 source="probe", target_at="1", collected_at="2", index_digest="i",
                 analyzer_version="2", schema_version="1", config="x")
    pairs = frozenset({("north", "a1"), ("south", "a2")})

    def test_crossed_pairs_are_restricted_without_filtering_history(self):
        traces = [self.trace, dict(self.trace, commit="a2"),
                  dict(self.trace, repository="south"),
                  dict(self.trace, repository="south", commit="a2")]
        history = [dict(traces[1], source="index")]
        baseline = lookup_observations(traces, history, organization="atlas")
        self.assertEqual([row["status"] for row in baseline],
                         ["mismatch", "candidate", "mismatch", "mismatch"])
        self.assertEqual(lookup_observations(
            traces, history, organization="atlas", trace_repository_commits=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])

    def test_intersects_existing_filters_and_grants(self):
        for filters in (dict(repository="south"), dict(commit="a2"), dict(run_grants=set()),
                        dict(trace_source_repositories={("probe", "south")}),
                        dict(trace_commit_builds={("a2", "b")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="atlas",
                    trace_repository_commits=self.pairs, **filters), [{"status": "restricted"}])

    def test_missing_and_malformed_trace_fields(self):
        for key in ("repository", "commit"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="atlas",
                trace_repository_commits=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_history(self):
        valid = ("north", "a1")
        for pairs in (None, set(), [valid], {valid, ("south",)}, {valid, (" ", "a2")},
                      {valid, ("south", 2)}, {("north", "a")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="atlas", trace_repository_commits=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="atlas", trace_repository_commits={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
