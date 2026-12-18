"""Exact version and collection tick selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentVersionTicksTest(unittest.TestCase):
    scope = Scope("ridge", "lab", "index", "b4", 31)
    pairs = frozenset({("alpha", 1), ("beta", 7)})

    def row(self, version, tick):
        return dict(scope=self.scope, source="catalog", originalRef="shared",
                    kind="observed", version=version, collectedAt=tick)

    def read(self, rows, pairs=pairs, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope, coverage="complete",
                                    expected_version_collections=pairs, **options)

    def test_crossed_pairs_excluded_before_limit_and_ordering(self):
        rows = [self.row("alpha", 7), self.row("beta", 1),
                self.row("alpha", 1), self.row("beta", 7)]
        result = self.read(rows, limit=2)
        self.assertEqual(result["status"], "complete")
        self.assertEqual([(r["version"], r["collectedAt"]) for r in result["records"]],
                         [("alpha", 1), ("beta", 7)])
        newest = self.read(rows, limit=1, newest_first=True)
        self.assertEqual(newest["status"], "truncated")
        self.assertEqual(newest["records"][0]["version"], "beta")

    def test_intersections_and_empty_result(self):
        rows = [self.row("alpha", 1), self.row("alpha", 7), self.row("beta", 7)]
        result = self.read(rows, set(self.pairs) | {("alpha", 7)},
                           expected_versions={"alpha"}, expected_ref_collections={("shared", 7)})
        self.assertEqual(result["gaps"], ["version-mismatch"])
        self.assertEqual([(r["version"], r["collectedAt"]) for r in result["records"]],
                         [("alpha", 7)])
        empty = self.read(rows[:2], expected_collection_ticks={7})
        self.assertEqual(empty["status"], "no-data")
        self.assertEqual(empty["records"], [])

    def test_missing_fields_and_boolean_tick(self):
        undated = self.row("beta", 7)
        del undated["collectedAt"]
        result = self.read([undated, self.row(None, 7), self.row("alpha", True)])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown", "missing-origin"])
        self.assertEqual(result["records"], [])

    def test_grant_required_before_validation_or_scan(self):
        denied = query_agent_evidence(None, {}, self.scope, expected_version_collections=set())
        self.assertEqual(denied, {"status": "authorization-restricted", "records": []})

    def test_invalid_pairs_rejected_before_scan(self):
        for pairs in (set(), [("alpha", 1)], {"ab"}, {("a",)}, {("a", 1, 2)},
                      {(None, 1)}, {("a", 1), (" ", 7)}, {("a", True)}, {("a", 1.0)},
                      {("a", "1")}):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
