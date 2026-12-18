"""#7 Select one artifact within a build across traces and analysis history."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationArtifactFilterTest(unittest.TestCase):
    missing = dict(org="studio", environment="qa", service="audio", repository="mix",
                   commit="c", build="b", module="codec", method="Track.encode()",
                   run="r", index_digest="i", analyzer_version="1", schema_version="2",
                   config="base", source="span", target_at="1", collected_at="2")
    trace = dict(missing, artifact_digest="ab")
    other = dict(missing, artifact_digest="abc")

    def test_exact_digest_filters_both_sides_within_the_same_build(self):
        traces = [self.other, self.trace, self.missing, dict(self.trace, build="other")]
        history = [dict(row, source="index") for row in traces]
        options = dict(organization="studio", build="b")
        hidden, result, *rest = lookup_observations(
            traces, iter(history), artifact_digest="ab", **options)
        self.assertEqual([hidden, *rest], [{"status": "restricted"}] * 3)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result, lookup_observations([self.trace], [history[1]], **options)[0])
        unfiltered, = lookup_observations([self.trace], history, **options)
        self.assertEqual(len(unfiltered["checks"]), 3)
        self.assertEqual(unfiltered["status"], "candidate")

    def test_required_digest_comparison_without_filter_preserves_missing_and_mismatch(self):
        options = dict(organization="studio", require_artifact_digest=True)
        for row, status in ((self.other, "mismatch"), (self.missing, "unknown")):
            with self.subTest(status=status):
                result, = lookup_observations([self.trace], [row], **options)
                self.assertEqual(result["status"], status)
                filtered, = lookup_observations([self.trace], [row], artifact_digest="ab", **options)
                self.assertEqual(filtered["status"], "no-snapshot")
                self.assertEqual(filtered["checks"], [])

    def test_invalid_or_inexact_digest(self):
        for digest in (None, "", " ", False, 2, "AB", "ab ", "a"):
            with self.subTest(digest=digest):
                result = lookup_observations(
                    [self.trace], [], organization="studio", artifact_digest=digest)
                self.assertEqual(result, [{"status": "restricted"}])

    def test_digest_intersects_current_grants(self):
        grant = ("studio", "qa", "audio", "mix", "c", "b", "codec", "Track.encode()", "r")
        grants = {grant}
        options = dict(organization="studio", artifact_digest="ab", run_grants=grants)
        result, = lookup_observations([self.trace], [dict(self.trace, run="s")], **options)
        self.assertEqual(result["status"], "no-snapshot")
        grants.remove(grant)
        self.assertEqual(lookup_observations([self.trace], None, **options),
                         [{"status": "restricted"}])
