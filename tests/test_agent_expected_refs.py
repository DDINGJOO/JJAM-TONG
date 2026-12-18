"""Synthetic multi-reference queries for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentExpectedRefsTest(unittest.TestCase):
    scope = Scope("lab", "west", "meter", "build-2", 4)
    first = dict(scope=scope, source="archive", originalRef="A", version="2", collectedAt=5)
    second = dict(first, originalRef="B", collectedAt=7)

    def query(self, rows, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", expected_source="archive", **options)

    def test_one_limit_and_order_across_matching_references(self):
        rows = [dict(self.first, source="other", collectedAt=10),
                dict(self.first, originalRef="AB", collectedAt=9),
                self.first, self.second, dict(self.first, collectedAt=8)]
        result = self.query(rows, expected_refs={"A", "B"}, limit=2, newest_first=True)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual([(r["originalRef"], r["collectedAt"]) for r in result["records"]],
                         [("A", 8), ("B", 7)])

    def test_single_reference_intersection(self):
        rows = [self.first, self.second]
        result = self.query(rows, expected_refs=frozenset({"A", "B"}), expected_ref="B")
        self.assertEqual(result["status"], "complete")
        self.assertEqual([r["originalRef"] for r in result["records"]], ["B"])
        result = self.query(rows, expected_refs={"A", "b"}, expected_ref="B")
        self.assertEqual(result["status"], "no-data")
        self.assertEqual(result["records"], [])

    def test_only_selected_versions_contribute_mismatches(self):
        rows = [self.first, dict(self.second, version="1")]
        self.assertEqual(self.query(rows, expected_refs={"A"}, expected_version="2")["gaps"], [])
        result = self.query(rows, expected_refs={"A", "B"}, expected_version="2", limit=1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["version-mismatch"])
        self.assertEqual([r["originalRef"] for r in result["records"]], ["A"])

    def test_grant_then_validation_before_scan(self):
        self.assertEqual(query_agent_evidence(None, {}, self.scope, expected_refs=set()),
                         {"status": "authorization-restricted", "records": []})
        for refs in (set(), frozenset(), "A", ["A"], {"A": True}, {"A", " "}, {"A", 2}):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                self.query(None, expected_refs=refs)
