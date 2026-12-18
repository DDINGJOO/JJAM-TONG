"""#7 Select execution traces by exact build and artifact digest pairs."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationBuildArtifactsTest(unittest.TestCase):
    trace = dict(org="lab", environment="qa", service="maps", repository="geo",
                 commit="abc", build="v1", module="tiles", method="draw()",
                 run="r", source="probe", target_at="1", collected_at="2",
                 index_digest="i", analyzer_version="2", schema_version="1",
                 config="c", artifact_digest="A")
    pairs = frozenset({("v1", "A"), ("v2", "B")})

    def test_crossed_pairs_and_multiple_artifacts_per_build(self):
        traces = [self.trace, dict(self.trace, run="r2", artifact_digest="B"),
                  dict(self.trace, build="v2"), dict(self.trace, build="v2", run="r2", artifact_digest="B")]
        baseline = lookup_observations(traces, traces, organization="lab", require_artifact_digest=True)
        self.assertEqual([row["status"] for row in baseline], ["candidate"] * 4)
        self.assertEqual(lookup_observations(
            traces, traces, organization="lab", require_artifact_digest=True,
            trace_build_artifacts=self.pairs),
            [baseline[0], {"status": "restricted"}, {"status": "restricted"}, baseline[3]])
        self.assertEqual(lookup_observations(
            traces[:2], traces, organization="lab", require_artifact_digest=True,
            trace_build_artifacts={("v1", "A"), ("v1", "B")}), baseline[:2])

    def test_selected_trace_retains_same_run_conflict(self):
        history = [self.trace, dict(self.trace, artifact_digest="B")]
        result = lookup_observations(
            [self.trace], history, organization="lab", require_artifact_digest=True,
            trace_build_artifacts=self.pairs)
        self.assertEqual(result[0]["status"], "conflict")
        self.assertEqual(result[0]["conflicts"], ["r"])

    def test_analysis_digest_comparison_is_independent(self):
        history = [dict(self.trace, source="index", artifact_digest="B")]
        for strict, status in ((False, "candidate"), (True, "mismatch")):
            result = lookup_observations(
                [self.trace], history, organization="lab", trace_build_artifacts=self.pairs,
                require_artifact_digest=strict)
            self.assertEqual(result[0]["status"], status)

    def test_access_and_existing_filters(self):
        for filters in (dict(run_grants=set()), dict(build="v2"), dict(artifact_digest="B"),
                        dict(trace_source_artifacts={("probe", "B")}),
                        dict(trace_commit_builds={("abc", "v2")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [self.trace], organization="lab", trace_build_artifacts=self.pairs,
                    **filters), [{"status": "restricted"}])

    def test_missing_or_malformed_fields(self):
        for key in ("build", "artifact_digest"):
            missing = self.trace.copy()
            del missing[key]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{key: []})], [], organization="lab",
                trace_build_artifacts=self.pairs), [{"status": "restricted"}] * 2)

    def test_invalid_selection_and_empty_results(self):
        valid = ("v1", "A")
        for pairs in (None, [valid], set(), {valid, ("v2",)}, {valid, (" ", "B")},
                      {valid, ("v2", " ")}, {valid, ("v2", 1)}, {("v1", "a")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_build_artifacts=pairs),
                    [{"status": "restricted"}])
        self.assertEqual(lookup_observations(
            [], [], organization="lab", trace_build_artifacts=self.pairs), [])
        result = lookup_observations(
            [self.trace], [], organization="lab", trace_build_artifacts={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
