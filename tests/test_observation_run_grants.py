"""#7. Compare only pairs of readable runs from the requested build and method."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationRunGrantsTest(unittest.TestCase):
    def setUp(self):
        self.scope = dict(org="studio", environment="test", service="audio", repository="mix",
                          commit="c", build="42", module="fx", method="Echo.apply()")
        self.old = dict(self.scope, run="first", index_digest="i", analyzer_version="1",
                        schema_version="2", config="dry", source="original", target_at="1",
                        collected_at="2")
        self.new = dict(self.old, run="second", config="wet", source="reanalysis")
        self.left = ("studio", "test", "audio", "mix", "c", "42", "fx", "Echo.apply()", "first")
        self.right = self.left[:-1] + ("second",)

    def compare(self, grants, rows):
        return compare_analysis_runs(self.scope, rows, organization="studio", before="first",
                                     after="second", run_grants=grants)

    def test_revocation_redacts_both_sides_before_reading_history(self):
        grants = {self.left, self.right}
        result = self.compare(grants, [self.old, self.new])
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "dry", "after": "wet"}})
        grants.remove(self.right)
        for denied in (grants, {self.right}, set(), None, ["first", "second"]):
            history = iter([self.old, self.new])
            self.assertEqual(self.compare(denied, history), {"status": "restricted"})
            self.assertIs(next(history), self.old)

    def test_other_build_cannot_authorize_or_signal_a_snapshot(self):
        foreign = self.right[:5] + ("43",) + self.right[6:]
        self.assertEqual(self.compare({self.left, foreign}, [self.old, self.new]),
                         {"status": "restricted"})
        grants = frozenset((self.left, self.right))
        absent = self.compare(grants, [self.old])
        self.assertEqual(absent["status"], "no-snapshot")
        self.assertEqual(self.compare(grants, [self.old, dict(self.new, build="43")]), absent)
