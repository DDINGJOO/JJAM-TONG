"""#7 Distinguish artifacts with a shared build name by trace source."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationTraceSourceArtifactsTest(unittest.TestCase):
    trace = dict(org="lab", environment="qa", service="lake", repository="maps",
                 commit="a", build="stable", module="depth", method="Probe.read()",
                 run="r", source="pier", target_at="1", collected_at="4",
                 index_digest="i", analyzer_version="2", schema_version="1",
                 config="c", artifact_digest="A")
    pairs = frozenset({("pier", "A"), ("boat", "B")})

    def test_crossed_pairs_and_independent_digest_comparison(self):
        traces = [self.trace, dict(self.trace, artifact_digest="B"),
                  dict(self.trace, source="boat"), dict(self.trace, source="boat", artifact_digest="B")]
        analysis = dict(self.trace, source="index")
        match, crossed, reverse, other = lookup_observations(
            traces, [analysis], organization="lab", trace_source_artifacts=self.pairs,
            require_artifact_digest=True)
        self.assertEqual(match["candidates"], [analysis])
        self.assertEqual([crossed, reverse], [{"status": "restricted"}] * 2)
        self.assertEqual(other["status"], "mismatch")
        self.assertEqual(other["checks"][0]["differences"], ["artifact_digest"])
        result = lookup_observations(
            traces[-1:], [analysis], organization="lab", trace_source_artifacts=self.pairs)
        self.assertEqual(result[0]["status"], "candidate")

    def test_access_and_filter_intersection(self):
        for filters in (dict(run_grants=set()), dict(artifact_digest="B"),
                        dict(trace_sources={"boat"}), dict(trace_source_builds={("pier", "next")})):
            with self.subTest(filters=filters):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_artifacts=self.pairs,
                    **filters), [{"status": "restricted"}])

    def test_missing_or_invalid_fields_and_empty_history(self):
        for field in ("source", "artifact_digest"):
            missing = self.trace.copy()
            del missing[field]
            self.assertEqual(lookup_observations(
                [missing, dict(self.trace, **{field: []})], [], organization="lab",
                trace_source_artifacts=self.pairs), [{"status": "restricted"}] * 2)
        valid = ("pier", "A")
        for pairs in (None, [valid], set(), {valid, ("boat",)}, {valid, ("boat", " ")},
                      {valid, ("boat", 1)}, {("pier", "a")}):
            with self.subTest(pairs=pairs):
                self.assertEqual(lookup_observations(
                    [self.trace], [], organization="lab", trace_source_artifacts=pairs),
                    [{"status": "restricted"}])
        result = lookup_observations(
            [self.trace], [], organization="lab", trace_source_artifacts={valid})
        self.assertEqual(result[0]["status"], "no-snapshot")
