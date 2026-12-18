"""#7. Compare two analysis runs from a single selected source."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaSourceTest(unittest.TestCase):
    scope = dict(org="harbor", environment="qa", service="cargo", repository="fleet",
                 commit="a", build="b", module="manifest/io", method="Load.read()")
    old = dict(scope, run="r1", index_digest="i", analyzer_version="1", schema_version="2",
               config="a", source="index", target_at="1", collected_at="2", known_at=3)
    new = dict(old, run="r2", config="b", known_at=4)

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="harbor",
                                     before="r1", after="r2", **options)

    def test_source_precedes_conflict_detection_on_both_sides(self):
        rows = [dict(self.old, source="mirror", config="x"), self.old,
                self.new, dict(self.new, source="mirror", config="y")]
        self.assertEqual(self.compare(rows)["status"], "conflict")
        for source, before, after in (("index", "a", "b"), ("mirror", "x", "y")):
            result = self.compare(iter(rows), analysis_source=source)
            self.assertEqual(result["status"], "compared")
            self.assertEqual(result["changes"], {"config": {"before": before, "after": after}})

    def test_missing_or_inexact_source_cannot_supply_a_run(self):
        missing = self.new.copy()
        del missing["source"]
        rows = [self.old, missing, dict(self.new, source="mirror")]
        result = self.compare(rows, analysis_source="index")
        self.assertEqual(result["after"], {"run": "r2", "status": "no-snapshot"})
        self.assertEqual(result["changes"], {})
        for source in (None, "", " ", False, 1, "Index", "index "):
            result = self.compare([self.old, self.new], analysis_source=source)
            self.assertEqual(result["status"], "no-snapshot")
            self.assertNotIn("record", result["before"])

    def test_cutoff_and_grants_still_apply_to_selected_history(self):
        rows = [self.old, self.new, dict(self.new, source="mirror", known_at=None)]
        left = tuple(self.scope.values()) + ("r1",)
        right = left[:-1] + ("r2",)
        options = dict(analysis_source="index", run_grants={left, right})
        self.assertEqual(self.compare(rows, known_at=3, **options)["status"], "no-snapshot")
        self.assertEqual(self.compare(rows, known_at=4, **options)["status"], "compared")
        rows.append(dict(self.old, known_at=None))
        self.assertEqual(self.compare(rows, known_at=4, **options)["reason"], "missing-analysis-time")
        options["run_grants"].remove(right)
        self.assertEqual(self.compare(None, **options), {"status": "restricted"})
