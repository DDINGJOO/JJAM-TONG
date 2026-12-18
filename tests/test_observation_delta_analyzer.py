"""#7. Select each run's analyzer version alongside its index."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaAnalyzerTest(unittest.TestCase):
    scope = dict(org="press", environment="qa", service="layout", repository="print",
                 commit="c", build="b", module="packages/page", method="Page.draw()")
    old = dict(scope, run="left", index_digest="A", analyzer_version="v1", source="cache",
               schema_version="2", config="standard", target_at="1", collected_at="2", known_at=3)
    new = dict(old, run="right", index_digest="B", analyzer_version="v2", known_at=5)
    pins = dict(before_analyzer_version="v1", after_analyzer_version="v2")

    def compare(self, rows, **options):
        return compare_analysis_runs(self.scope, rows, organization="press",
                                     before="left", after="right", **options)

    def test_version_and_index_must_match_on_the_same_record(self):
        rows = [self.old, dict(self.old, analyzer_version="v2"), self.new,
                dict(self.new, analyzer_version="v1", known_at=None)]
        for side, version in (("before", "v1"), ("after", "v2")):
            result = self.compare(rows, **{side + "_analyzer_version": version})
            self.assertEqual(result[side]["status"], "candidate")
            self.assertEqual(result["status"], "conflict")
        rows.append(dict(self.new, index_digest="A"))
        self.assertEqual(self.compare(rows, **self.pins)["after"]["status"], "conflict")
        selected = dict(self.pins, before_index_digest="A", after_index_digest="B", known_at=5)
        result = self.compare(iter(rows), **selected)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"index_digest": {"before": "A", "after": "B"},
                                             "analyzer_version": {"before": "v1", "after": "v2"}})
        conflict = self.compare(rows + [dict(self.old, config="alternate")], **selected)
        self.assertEqual(conflict["before"]["status"], "conflict")
        self.assertEqual(conflict["changes"], {})

    def test_invalid_or_missing_versions_do_not_match(self):
        for side, row in (("before", self.old), ("after", self.new)):
            for value in (None, "", " ", 1, row["analyzer_version"] + " ", "v3"):
                result = self.compare([self.old, self.new], **{side + "_analyzer_version": value})
                self.assertEqual(result[side]["status"], "no-snapshot")
                self.assertEqual(result["changes"], {})
            incomplete = row.copy()
            del incomplete["analyzer_version"]
            rows = [incomplete, self.new] if side == "before" else [self.old, incomplete]
            self.assertEqual(self.compare(rows)[side]["missing"], ["analyzer_version"])
            self.assertEqual(self.compare(rows, **self.pins)[side]["status"], "no-snapshot")

    def test_selected_versions_still_require_both_grants_and_visible_runs(self):
        for run in ("left", "right"):
            grants = {tuple(self.scope.values()) + (run,)}
            self.assertEqual(self.compare(None, run_grants=grants, **self.pins),
                             {"status": "restricted"})
        result = self.compare([self.old, self.new], known_at=4, **self.pins)
        self.assertEqual(result["after"]["status"], "no-snapshot")
