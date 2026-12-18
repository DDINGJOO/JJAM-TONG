"""#7 Select exact repository and module pairs on traces only."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationRepositoryModulesTest(unittest.TestCase):
    trace = dict(org="delta", environment="qa", service="queue", repository="core",
                 commit="c", build="12", module="tasks", method="poll()", run="r",
                 source="probe", target_at="1", collected_at="2", index_digest="i",
                 analyzer_version="2", schema_version="1", config="x")
    pairs = frozenset({("core", "tasks"), ("mirror", "lib/jobs")})

    def test_crossed_pairs_are_restricted_without_filtering_history(self):
        traces = [dict(self.trace, repository=repo, module=module)
                  for repo in ("core", "mirror") for module in ("tasks", "lib/jobs")]
        history = [dict(traces[1], source="index")]
        baseline = lookup_observations(traces, history, organization="delta")
        self.assertEqual([row["status"] for row in baseline],
                         ["mismatch", "candidate", "mismatch", "mismatch"])
        self.assertEqual(lookup_observations(
            traces, history, organization="delta", trace_repository_modules=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])

    def test_intersects_other_filters_and_grants(self):
        for filters in (dict(repository="mirror"), dict(module="lib/jobs"), dict(run_grants=set()),
                        dict(trace_repository_builds={("core", "34")}),
                        dict(trace_build_modules={("12", "lib/jobs")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="delta",
                    trace_repository_modules=self.pairs, **filters), [{"status": "restricted"}])

    def test_missing_or_malformed_fields_and_empty_history(self):
        traces = [self.trace]
        for key in ("repository", "module"):
            missing = self.trace.copy()
            del missing[key]
            traces.extend([missing, dict(self.trace, **{key: []})])
        rows = lookup_observations(traces, [], organization="delta",
                                   trace_repository_modules={("core", "tasks")})
        self.assertEqual(rows[0]["status"], "no-snapshot")
        self.assertEqual(rows[1:], [{"status": "restricted"}] * 4)

    def test_malformed_selection_rejects_even_valid_members(self):
        valid = ("core", "tasks")
        for pairs in (None, set(), [valid], {valid, ("mirror",)}, {valid, (" ", "jobs")},
                      {valid, ("mirror", 34)}, {("core", "task")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="delta", trace_repository_modules=pairs),
                    [{"status": "restricted"}])
