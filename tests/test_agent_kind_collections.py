"""Exact evidence kind and collection tick selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentKindCollectionsTest(unittest.TestCase):
    scope = Scope("delta", "lab", "meter", "r8", 45)
    pairs = frozenset({("observed", 1), ("candidate", 9)})

    def row(self, kind, tick):
        return dict(scope=self.scope, source="ledger", originalRef="shared",
                    version="v2", kind=kind, collectedAt=tick)

    def read(self, rows, pairs=pairs, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope, coverage="complete",
                                    expected_kind_collections=pairs, **options)

    def test_crossed_pairs_are_excluded_before_ordering_and_limit(self):
        rows = [self.row("observed", 9), self.row("candidate", 1),
                self.row("observed", 1), self.row("candidate", 9)]
        result = self.read(rows, include_kind=True, limit=2)
        self.assertEqual(result["status"], "complete")
        self.assertEqual([(r["kind"], r["collectedAt"]) for r in result["records"]],
                         [("observed", 1), ("candidate", 9)])
        newest = self.read(rows, newest_first=True, limit=1)
        self.assertEqual(newest["status"], "truncated")
        self.assertEqual(newest["records"][0]["collectedAt"], 9)
        self.assertNotIn("kind", newest["records"][0])

    def test_intersection_without_kind_projection_and_empty_result(self):
        rows = [self.row("observed", 1), self.row("observed", 9), self.row("candidate", 9)]
        result = self.read(rows, set(self.pairs) | {("observed", 9)},
                           expected_kind="observed", expected_ref_collections={("shared", 9)})
        self.assertEqual([r["collectedAt"] for r in result["records"]], [9])
        empty = self.read(rows, expected_kinds={"observed"}, expected_collection_ticks={9})
        self.assertEqual(empty["status"], "no-data")
        self.assertEqual(empty["records"], [])

    def test_missing_and_invalid_fields_preserve_gaps(self):
        undated = self.row("candidate", 9)
        del undated["collectedAt"]
        untyped = self.row("observed", 1)
        del untyped["kind"]
        result = self.read([undated, untyped, self.row("observed", True), self.row("other", 1)])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["records"], [])
        self.assertEqual(result["gaps"], ["freshness-unknown", "kind-unknown"])

    def test_authorization_precedes_validation_and_scan(self):
        denied = query_agent_evidence(None, {}, self.scope, expected_kind_collections=set())
        self.assertEqual(denied, {"status": "authorization-restricted", "records": []})

    def test_invalid_pairs_rejected_before_scan(self):
        for pairs in (set(), [("observed", 1)], {"ab"}, {("observed",)}, {("observed", 1, 2)},
                      {("unknown", 1)}, {(None, 1)}, {("observed", True)}, {("candidate", 9.0)},
                      {("hypothesis", "1")}, {("observed", 1), ("other", 9)}):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
