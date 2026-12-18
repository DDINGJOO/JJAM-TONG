"""#7. Explicit run pairs must describe the same method and build."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs


class ObservationDeltaTest(unittest.TestCase):
    def setUp(self):
        self.scope = dict(org="lab", environment="east", service="maps", repository="geo",
                          commit="c", build="b", module="core", method="Tile.get(int)")
        self.old = dict(self.scope, run="a", index_digest="i", analyzer_version="1",
                        schema_version="2", config="x", source="one", target_at="3",
                        collected_at="7")
        self.new = dict(self.old, run="b", source="two", collected_at="4", config="y")

    def compare(self, *rows):
        return compare_analysis_runs(self.scope, iter(rows), organization="lab",
                                     before="a", after="b")

    def test_only_changed_conditions_in_requested_order(self):
        result = self.compare(self.new, self.old, self.new, dict(self.new, build="other"),
                              dict(self.new, org="elsewhere"), dict(self.new, run="latest"))
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["changes"], {"config": {"before": "x", "after": "y"}})
        self.assertEqual(result["after"]["record"], self.new)
        same = self.compare(self.old, dict(self.new, config="x"))
        self.assertEqual((same["status"], same["changes"]), ("compared", {}))

    def test_unavailable_or_ambiguous_runs_have_no_delta(self):
        for status, rows in (
            ("no-snapshot", [dict(self.new, org="foreign")]),
            ("mismatch", [dict(self.new, build="other")]),
            ("mismatch", [dict(self.new, method="Tile.get()")]),
            ("unknown", [dict(self.new, module=" ")]),
            ("unknown", [dict(self.new, analyzer_version=None)]),
            ("conflict", [self.new, dict(self.new, index_digest="different")]),
        ):
            with self.subTest(status=status):
                result = self.compare(self.old, *rows)
                self.assertEqual((result["status"], result["changes"]), (status, {}))
                self.assertEqual(result["after"]["status"], status)

    def test_unauthorized_scope_is_redacted(self):
        self.scope["org"] = "foreign"
        self.assertEqual(self.compare(self.old, self.new), {"status": "restricted"})
