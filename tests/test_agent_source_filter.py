"""Synthetic single-source evidence selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentSourceFilterTest(unittest.TestCase):
    scope = Scope("lab", "west", "ledger", "build-5", 7)
    row = dict(scope=scope, source="feed", originalRef="event/A", version="5", collectedAt=8)

    def query(self, rows, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", limit=1, **options)

    def test_same_reference_and_version_across_sources(self):
        rows = [dict(self.row, source="feed-old"), self.row, dict(self.row, source="Feed")]
        result = self.query(rows, expected_source="feed", expected_ref="event/A",
                            expected_version="5")
        self.assertEqual(result["status"], "complete")
        self.assertEqual([r["source"] for r in result["records"]], ["feed"])
        self.assertEqual(self.query(rows, expected_source="feed ")["status"], "no-data")
        self.assertEqual(self.query(rows + [self.row], expected_source="feed")["status"],
                         "truncated")
        default = self.query(rows)
        self.assertEqual(default["status"], "truncated")
        self.assertEqual(default["records"][0]["source"], "feed-old")

    def test_other_sources_do_not_contribute_gaps(self):
        other = dict(self.row, source="archive")
        rows = [dict(other, collectedAt=12), dict(other, originalRef=None),
                dict(other, version="4"), self.row]
        result = self.query(rows, expected_source="feed", expected_version="5",
                            as_of=9, max_age=1)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["records"][0]["freshness"], "fresh")
        mismatch = self.query(rows, expected_source="feed", expected_version="4")
        self.assertEqual(mismatch["gaps"], ["version-mismatch"])
        self.assertEqual(mismatch["records"], [])

    def test_unattributable_rows_still_report_gaps_after_limit(self):
        missing = self.row.copy()
        del missing["source"]
        for row in (missing, dict(self.row, source=" "), dict(self.row, source=3)):
            with self.subTest(row=row):
                result = self.query([self.row, row], expected_source="feed")
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["gaps"], ["missing-origin"])

    def test_revocation_precedes_validation_and_scan(self):
        grants = {self.scope: True}
        result = query_agent_evidence([self.row], grants, self.scope, expected_source="feed")
        self.assertEqual(len(result["records"]), 1)
        grants.clear()
        for source in ("feed", ""):
            self.assertEqual(query_agent_evidence(None, grants, self.scope, expected_source=source),
                             {"status": "authorization-restricted", "records": []})
        for source in ("", " ", 3):
            with self.assertRaises(ValueError):
                self.query([], expected_source=source)
