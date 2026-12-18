"""#7. Limit each run to what was known at its own comparison time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationRunCutoffsTest(unittest.TestCase):
    scope = dict(org="lab", environment="qa", service="maps", repository="atlas",
                 commit="c", build="b", module="geo/tiles", method="Tile.load()")
    old = dict(scope, run="left", index_digest="i", analyzer_version="1",
               schema_version="2", config="a", source="index", target_at="3",
               collected_at="4", known_at=0)
    new = dict(old, run="right", config="b", known_at=6)

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="lab",
                                     before="left", after="right", **options)

    def test_each_inclusive_cutoff_precedes_conflict_detection(self):
        rows = [dict(self.old, known_at=1, config="late-left"), self.new,
                dict(self.new, known_at=7, config="late-right"), self.old]
        result = self.compare(iter(rows), before_known_at=0, after_known_at=6)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "a", "after": "b"}})
        self.assertNotIn("late-", repr(result))
        for left, right, side in ((1, 6, "before"), (0, 7, "after")):
            result = self.compare(rows, before_known_at=left, after_known_at=right)
            self.assertEqual(result[side]["status"], "conflict")
            self.assertEqual(result["changes"], {})

    def test_common_cutoff_caps_both_sides(self):
        result = self.compare([self.old, self.new, dict(self.old, config="late", known_at=6)],
                              known_at=5, before_known_at=8, after_known_at=6)
        self.assertEqual(result["before"]["status"], "candidate")
        self.assertEqual(result["after"]["status"], "no-snapshot")
        self.assertEqual(result["changes"], {})

    def test_only_bounded_runs_require_analysis_time(self):
        undated = self.new.copy()
        del undated["known_at"]
        rows = [self.old, undated]
        self.assertEqual(self.compare(rows, before_known_at=0)["status"], "compared")
        result = self.compare(rows + [self.new], after_known_at=6)
        self.assertEqual(result["after"]["reason"], "missing-analysis-time")
        self.assertEqual((result["status"], result["changes"]), ("unknown", {}))

    def test_permissions_precede_validation_and_history_reads(self):
        for key, run in (("before_known_at", "left"), ("after_known_at", "right")):
            grants = {tuple(self.scope.values()) + (run,)}
            for invalid in (False, "6", 1.5):
                options = {key: invalid, "known_at": 6}
                self.assertEqual(self.compare(None, run_grants=grants, **options),
                                 {"status": "restricted"})
                self.assertEqual(self.compare(None, **options),
                                 {"status": "unknown", "reason": "invalid-cutoff", "changes": {}})
