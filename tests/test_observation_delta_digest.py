"""#7. An optional artifact digest binds both sides of a run comparison."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaDigestTest(unittest.TestCase):
    def setUp(self):
        self.scope = dict(org="lab", environment="west", service="mail", repository="post",
                          commit="c", build="b", module="worker", method="Queue.take()")
        self.old = dict(self.scope, run="first", index_digest="i", analyzer_version="1",
                        schema_version="2", config="x", source="catalog", target_at="1",
                        collected_at="2", artifact_digest="A")
        self.new = dict(self.old, run="second", config="y")

    def compare(self, *rows, strict=True):
        return compare_analysis_runs(self.scope, iter(rows), organization="lab",
                                     before="first", after="second", require_artifact_digest=strict)

    def test_equal_digest_allows_delta_and_identical_duplicates(self):
        result = self.compare(self.new, self.old, self.new)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "x", "after": "y"}})

    def test_missing_digest_identifies_the_incomplete_run(self):
        del self.old["artifact_digest"]
        result = self.compare(self.old, self.new)
        self.assertEqual((result["status"], result["changes"]), ("unknown", {}))
        self.assertEqual(result["before"]["missing"], ["artifact_digest"])

    def test_different_artifacts_and_conflicting_rows_are_distinct(self):
        other = dict(self.new, artifact_digest="B")
        result = self.compare(self.old, other)
        self.assertEqual((result["status"], result["changes"]), ("mismatch", {}))
        self.assertEqual(result["differences"], ["artifact_digest"])
        conflict = self.compare(self.old, other, self.new)
        self.assertEqual((conflict["status"], conflict["changes"]), ("conflict", {}))
        self.assertEqual(conflict["after"]["records"], [other, self.new])
        default = self.compare(self.old, other, self.new, strict=False)
        self.assertEqual(default["status"], "compared")
        self.assertNotIn("artifact_digest", default["after"]["record"])
