"""Synthetic version selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentExpectedVersionTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("lab", "east", "radio", "build-4", 7)
        self.grants = {self.scope: True}
        self.row = dict(scope=self.scope, source="archive", originalRef="item/1",
                        version="R2", collectedAt=10)
        self.other = dict(self.row, originalRef="item/2", version="r2")

    def read(self, *rows, **options):
        return query_agent_evidence(rows, self.grants, self.scope, coverage="complete",
                                    limit=1, **options)

    def test_exact_version_filters_before_limit_and_reports_late_mismatches(self):
        for rows in ((self.other, self.row), (self.row, self.other)):
            result = self.read(*rows, expected_version="R2")
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["gaps"], ["version-mismatch"])
            self.assertEqual([r["originalRef"] for r in result["records"]], ["item/1"])

    def test_only_mismatches_cannot_confirm_absence(self):
        result = self.read(self.row, expected_version="r2")
        self.assertEqual(result["records"], [])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["version-mismatch"])

    def test_only_visible_valid_origins_can_report_mismatch(self):
        missing = self.row.copy()
        del missing["version"]
        result = self.read(missing, dict(self.other, collectedAt=11),
                           dict(self.other, scope=self.scope._replace(tick=8)), self.row,
                           expected_version="R2", as_of=10, max_age=0)
        self.assertEqual(result["gaps"], ["missing-origin", "not-yet-collected"])
        self.assertEqual(result["records"][0]["freshness"], "fresh")

    def test_revocation_precedes_version_validation_and_scan(self):
        self.grants.clear()
        for version in ("R2", ""):
            self.assertEqual(self.read(self.other, expected_version=version),
                             {"status": "authorization-restricted", "records": []})

    def test_invalid_filter_is_rejected_even_without_rows(self):
        for version in ("", "  ", 2, False):
            with self.assertRaises(ValueError):
                self.read(expected_version=version)

    def test_default_keeps_input_order_across_versions(self):
        result = self.read(self.other, self.row)
        self.assertEqual(result, self.read(self.other, self.row, expected_version=None))
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["records"][0]["version"], "r2")
