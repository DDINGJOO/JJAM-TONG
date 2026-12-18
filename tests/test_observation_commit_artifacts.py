"""#7 Select trace artifacts independently for each commit."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationCommitArtifactsTest(unittest.TestCase):
    trace = dict(org="lab", environment="qa", service="atlas", repository="maps",
                 commit="c1", build="b", module="geo", method="plot()", run="r1",
                 source="probe", target_at="1", collected_at="2", index_digest="i",
                 analyzer_version="2", schema_version="1", config="x", artifact_digest="A")
    pairs = frozenset({("c1", "A"), ("c2", "B")})

    def test_exact_pairs_and_multiple_artifacts_for_one_commit(self):
        other = dict(self.trace, run="r2", artifact_digest="B")
        traces = [self.trace, other, dict(self.trace, commit="c2"), dict(other, commit="c2")]
        baseline = lookup_observations(traces, traces, organization="lab", require_artifact_digest=True)
        self.assertEqual([row["status"] for row in baseline], ["candidate"] * 4)
        self.assertEqual(lookup_observations(
            traces, traces, organization="lab", require_artifact_digest=True,
            trace_commit_artifacts=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])
        self.assertEqual(lookup_observations(
            traces[:2], traces, organization="lab", require_artifact_digest=True,
            trace_commit_artifacts={("c1", "A"), ("c1", "B")}), baseline[:2])

    def test_missing_build_stays_unknown_and_conflicts_remain_visible(self):
        missing = self.trace.copy()
        del missing["build"]
        history = [self.trace, dict(self.trace, artifact_digest="B")]
        unknown, conflict = lookup_observations(
            [missing, self.trace], history, organization="lab", require_artifact_digest=True,
            trace_commit_artifacts=self.pairs)
        self.assertEqual(unknown["status"], "unknown")
        self.assertEqual(unknown["missing_trace"], ["build"])
        self.assertEqual(conflict["status"], "conflict")

    def test_grants_and_other_filters_still_apply(self):
        for filters in (dict(run_grants=set()), dict(commit="c2"), dict(artifact_digest="B"),
                        dict(trace_build_artifacts={("b", "B")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="lab",
                    trace_commit_artifacts=self.pairs, **filters), [{"status": "restricted"}])

    def test_missing_or_malformed_trace_fields(self):
        for key in ("commit", "artifact_digest"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="lab",
                trace_commit_artifacts=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_results(self):
        valid = ("c1", "A")
        for pairs in (None, [valid], set(), {valid, ("c2",)}, {valid, (" ", "B")},
                      {valid, ("c2", " ")}, {valid, ("c2", 1)}, {("c1", "a")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_commit_artifacts=pairs),
                    [{"status": "restricted"}])
        self.assertEqual(lookup_observations(
            [], [], organization="lab", trace_commit_artifacts=self.pairs), [])
        result = lookup_observations(
            [self.trace], [], organization="lab", trace_commit_artifacts={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
