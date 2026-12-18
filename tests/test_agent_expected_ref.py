"""Synthetic original reference selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentExpectedRefTest(unittest.TestCase):
    scope = Scope("lab", "east", "sensor", "build-3", 8)
    row = dict(scope=scope, source="index", originalRef="ref/A", version="3", collectedAt=9)

    def query(self, rows, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", limit=1, **options)

    def test_only_exact_matches_count_toward_limit(self):
        rows = [dict(self.row, originalRef="ref/AB"), self.row, dict(self.row, originalRef="ref/a")]
        result = self.query(rows, expected_ref="ref/A")
        self.assertEqual(result["status"], "complete")
        self.assertEqual([r["originalRef"] for r in result["records"]], ["ref/A"])
        self.assertEqual(self.query(rows)["status"], "truncated")
        self.assertEqual(self.query(rows, expected_ref="ref/A ")["status"], "no-data")

    def test_missing_reference_after_limit_still_reports_gap(self):
        missing = self.row.copy()
        del missing["originalRef"]
        result = self.query([self.row, missing], expected_ref="ref/A")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["missing-origin"])

    def test_matching_reference_requires_requested_version(self):
        result = self.query([self.row], expected_ref="ref/A", expected_version="4")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["version-mismatch"])
        self.assertEqual(result["records"], [])

    def test_grant_precedes_validation_and_scan(self):
        self.assertEqual(query_agent_evidence(None, {}, self.scope, expected_ref=""),
                         {"status": "authorization-restricted", "records": []})
        for ref in (" ", 3):
            with self.assertRaises(ValueError):
                self.query([], expected_ref=ref)
