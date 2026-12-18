"""#7. Compare only analysis records known by the requested tick."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaTimeTest(unittest.TestCase):
    def setUp(self):
        self.scope = dict(org="studio", environment="dev", service="print", repository="press",
                          commit="c", build="b", module="layout", method="Page.render()")
        self.old = dict(self.scope, run="first", index_digest="i", analyzer_version="1",
                        schema_version="2", config="x", source="catalog", target_at="9",
                        collected_at="10", known_at=2)
        self.new = dict(self.old, run="second", config="y", known_at=4)

    def compare(self, *rows, cutoff=4):
        return compare_analysis_runs(self.scope, iter(rows), organization="studio",
                                     before="first", after="second", known_at=cutoff)

    def test_cutoff_precedes_conflict_detection_and_includes_boundary(self):
        rows = [dict(self.new, known_at=5, config="later"), self.new, self.old,
                dict(self.old, known_at=3)]
        early = self.compare(*rows, cutoff=3)
        self.assertEqual((early["status"], early["changes"]), ("no-snapshot", {}))
        self.assertNotIn("record", early["after"])
        result = self.compare(*rows)
        self.assertEqual(result["changes"], {"config": {"before": "x", "after": "y"}})
        self.assertNotIn("later", repr(result))
        for cutoff in (5, None):
            conflict = self.compare(*rows, cutoff=cutoff)
            self.assertEqual((conflict["status"], conflict["changes"]), ("conflict", {}))

    def test_uncertain_visibility_never_exposes_an_undated_record(self):
        undated = dict(self.new, config="hidden")
        del undated["known_at"]
        for row in (undated, dict(undated, known_at=True), dict(undated, known_at="3")):
            result = self.compare(self.old, self.new, row)
            self.assertEqual((result["status"], result["changes"]), ("unknown", {}))
            self.assertEqual(result["after"]["reason"], "missing-analysis-time")
            self.assertNotIn("hidden", repr(result))
        self.assertEqual(self.compare(self.old, self.new, cutoff=False),
                         {"status": "unknown", "reason": "invalid-cutoff", "changes": {}})

    def test_time_checks_are_scoped(self):
        foreign = dict(self.new, org="other", config="foreign")
        result = self.compare(self.old, self.new, foreign, dict(foreign, known_at=None),
                              dict(self.new, module="other", known_at=None))
        self.assertEqual(result["status"], "compared")
        self.assertNotIn("foreign", repr(result))
        self.scope["org"] = "other"
        self.assertEqual(self.compare(foreign, cutoff=False), {"status": "restricted"})
