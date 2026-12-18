"""#7. Pin the index used by each analysis run independently."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaIndexTest(unittest.TestCase):
    scope = dict(org="studio", environment="preview", service="score", repository="music",
                 commit="c", build="b", module="lib/chords", method="Chord.play()")
    old = dict(scope, run="first", index_digest="A", source="archive", analyzer_version="1",
               schema_version="2", config="base", target_at="1", collected_at="2", known_at=3)
    new = dict(old, run="second", index_digest="B", known_at=6)
    pins = dict(before_index_digest="A", after_index_digest="B")

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="studio",
                                     before="first", after="second", **options)

    def test_only_selected_indexes_contribute_to_conflicts_and_changes(self):
        rows = [self.old, dict(self.old, index_digest="B"), self.new,
                dict(self.new, index_digest="A", known_at=None)]
        self.assertEqual(self.compare(rows)["status"], "conflict")
        self.assertEqual(self.compare(rows, before_index_digest="A")["after"]["status"],
                         "conflict")
        self.assertEqual(self.compare(rows, after_index_digest="B")["before"]["status"],
                         "conflict")
        result = self.compare(iter(rows), known_at=6, **self.pins)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"index_digest": {"before": "A", "after": "B"}})
        conflict = self.compare(rows + [dict(self.new, config="other")], **self.pins)
        self.assertEqual(conflict["after"]["status"], "conflict")
        self.assertEqual(conflict["changes"], {})

    def test_filters_require_exact_nonblank_strings_and_missing_indexes_stay_unknown_by_default(self):
        for side, row in (("before", self.old), ("after", self.new)):
            for value in (None, "", " ", 1, row["index_digest"] + " ", "other"):
                result = self.compare([self.old, self.new], **{side + "_index_digest": value})
                self.assertEqual(result[side]["status"], "no-snapshot")
                self.assertEqual(result["changes"], {})
            incomplete = row.copy()
            del incomplete["index_digest"]
            rows = [incomplete, self.new] if side == "before" else [self.old, incomplete]
            self.assertEqual(self.compare(rows)[side]["missing"], ["index_digest"])
            self.assertEqual(self.compare(rows, **self.pins)[side]["status"], "no-snapshot")

    def test_matching_indexes_still_require_visible_times_and_both_grants(self):
        for run in ("first", "second"):
            grants = {tuple(self.scope.values()) + (run,)}
            self.assertEqual(self.compare(None, run_grants=grants, **self.pins),
                             {"status": "restricted"})
        rows = [self.old, self.new]
        self.assertEqual(self.compare(rows, known_at=5, **self.pins)["after"]["status"],
                         "no-snapshot")
        result = self.compare([self.old, dict(self.new, known_at=None)], known_at=6, **self.pins)
        self.assertEqual(result["after"]["reason"], "missing-analysis-time")
