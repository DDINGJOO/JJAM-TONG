"""#7. Select separate collection times for runs sharing a target time."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaCollectionsTest(unittest.TestCase):
    scope = dict(org="bay", environment="lab", service="tide", repository="water",
                 commit="c", build="b", module="levels/core", method="Level.read()")
    old = dict(scope, run="one", source="archive", index_digest="i", analyzer_version="1",
               schema_version="2", config="a", target_at="10", collected_at="11", known_at=4)
    new = dict(old, run="two", config="b", collected_at="13", known_at=7)
    times = dict(before_collected_at="11", after_collected_at="13")

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="bay",
                                     before="one", after="two", **options)

    def test_independent_collections_precede_conflict_and_visibility_checks(self):
        rows = [dict(self.new, collected_at="11", known_at=None), self.old,
                dict(self.old, collected_at="13", config="x"), self.new]
        self.assertEqual(self.compare(rows)["status"], "conflict")
        result = self.compare(iter(rows), before_target_at="10", after_target_at="10",
                              before_known_at=4, known_at=7, **self.times)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "a", "after": "b"}})
        self.assertEqual(self.compare(rows, after_known_at=6, **self.times)["after"]["status"],
                         "no-snapshot")

    def test_each_side_requires_an_exact_nonblank_string_when_specified(self):
        for side, row in (("before", self.old), ("after", self.new)):
            key = side + "_collected_at"
            for value in (None, "", " ", 11, row["collected_at"] + " ", "99"):
                result = self.compare([self.old, self.new], **{key: value})
                self.assertEqual(result[side]["status"], "no-snapshot")
                self.assertEqual(result["changes"], {})
            result = self.compare([self.old, self.new], **{key: row["collected_at"]})
            self.assertEqual(result["status"], "compared")

    def test_missing_collection_does_not_match(self):
        incomplete = self.new.copy()
        del incomplete["collected_at"]
        rows = [self.old, incomplete]
        self.assertEqual(self.compare(rows)["after"]["missing"], ["collected_at"])
        self.assertEqual(self.compare(rows, **self.times)["after"]["status"], "no-snapshot")

    def test_selected_records_still_obey_scope_target_time_and_conflicts(self):
        rows = [self.old, self.new]
        self.assertEqual(self.compare(rows, before_target_at="11", **self.times)["status"],
                         "no-snapshot")
        for changes, expected in ((dict(module="other"), "mismatch"),
                                  (dict(known_at=None), "unknown")):
            result = self.compare([self.old, dict(self.new, **changes)], known_at=7, **self.times)
            self.assertEqual(result["status"], expected)
        conflict = self.compare(rows + [dict(self.new, config="x")], **self.times)
        self.assertEqual(conflict["after"]["status"], "conflict")
        self.assertEqual(conflict["changes"], {})

    def test_both_grants_required_before_reading_rows(self):
        for run in ("one", "two"):
            grants = {tuple(self.scope.values()) + (run,)}
            self.assertEqual(self.compare(None, run_grants=grants, **self.times),
                             {"status": "restricted"})
