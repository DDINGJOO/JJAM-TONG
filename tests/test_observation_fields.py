"""#7. A reused build identifier can refer to different artifacts."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import (
    compare_observation, lookup_observation, lookup_observations,
)


class ArtifactDigestTest(unittest.TestCase):
    def setUp(self):
        self.trace = dict(
            org="lab", environment="test", service="maps", repository="atlas",
            commit="c1", build="nightly", module="tiles", method="Tile.load()",
            run="r1", index_digest="index-1", analyzer_version="2", schema_version="1",
            config="all", source="span/2", target_at="7", collected_at="8",
            artifact_digest="artifact-a",
        )
        self.analysis = dict(self.trace, source="index/3")

    def test_digest_is_an_additional_identity_field_only_on_request(self):
        other = dict(self.analysis, artifact_digest="artifact-b")
        default = compare_observation(self.trace, other)
        self.assertEqual(default["status"], "candidate")
        self.assertNotIn("artifact_digest", default["analysis"])
        strict = lookup_observation(self.trace, [other], require_artifact_digest=True)
        self.assertEqual(strict["status"], "mismatch")
        self.assertEqual(strict["checks"][0]["differences"], ["artifact_digest"])
        self.assertEqual(strict["candidates"], [])

    def test_missing_on_either_side_prevents_a_match(self):
        del self.trace["artifact_digest"]
        result = lookup_observation(self.trace, [self.analysis], require_artifact_digest=True)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["missing_trace"], ["artifact_digest"])
        result = compare_observation(self.analysis, dict(self.trace, artifact_digest=" "),
                                     require_artifact_digest=True)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["missing"]["analysis"], ["artifact_digest"])

    def test_matching_digest_does_not_override_build_identity(self):
        rows = [dict(self.analysis, build="release"), self.analysis]
        result, = lookup_observations([self.trace], rows, organization="lab",
                                      require_artifact_digest=True)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["checks"][0]["differences"], ["build"])
        self.assertEqual(result["candidates"], [self.analysis])
