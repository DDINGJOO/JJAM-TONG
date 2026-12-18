"""#7. Compare each analysis run at its own target time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaTargetsTest(unittest.TestCase):
    scope = dict(org="port", environment="qa", service="route", repository="maps",
                 commit="c", build="b", module="nav/grid", method="Grid.path()")
    old = dict(scope, run="first", source="archive", index_digest="i", analyzer_version="1",
               schema_version="2", config="a", target_at="12", collected_at="15", known_at=5)
    new = dict(old, run="second", source="live", config="b", target_at="14", known_at=8)
    targets = dict(before_target_at="12", after_target_at="14")

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="port",
                                     before="first", after="second", **options)

    def test_other_targets_do_not_create_conflicts_or_missing_time(self):
        rows = [self.new, dict(self.old, target_at="14", config="x"),
                dict(self.new, target_at="12", known_at=None), self.old]
        self.assertEqual(self.compare(rows)["status"], "conflict")
        result = self.compare(iter(rows), before_known_at=5, known_at=8, **self.targets)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "a", "after": "b"}})
        self.assertEqual(self.compare(rows, after_known_at=7, **self.targets)["after"]["status"],
                         "no-snapshot")

    def test_exact_nonblank_target_on_either_side(self):
        for side, row in (("before", self.old), ("after", self.new)):
            key = side + "_target_at"
            for value in (None, "", " ", 12, row["target_at"] + " ", "99"):
                result = self.compare([self.old, self.new], **{key: value})
                self.assertEqual(result[side]["status"], "no-snapshot")
                self.assertEqual(result["changes"], {})
            self.assertEqual(self.compare([self.old, self.new], **{key: row["target_at"]})
                             ["status"], "compared")

    def test_selected_target_preserves_conflicts_scope_and_source(self):
        rows = [self.old, self.new, dict(self.new, config="x")]
        self.assertEqual(self.compare(rows, **self.targets)["after"]["status"], "conflict")
        self.assertEqual(self.compare(rows, after_source="archive", **self.targets)
                         ["after"]["status"], "no-snapshot")
        other = dict(self.new, module="elsewhere")
        self.assertEqual(self.compare([self.old, other], **self.targets)["status"], "mismatch")

    def test_both_run_grants_required_before_reading_rows(self):
        for run in ("first", "second"):
            grants = {tuple(self.scope.values()) + (run,)}
            self.assertEqual(self.compare(None, run_grants=grants, **self.targets),
                             {"status": "restricted"})
