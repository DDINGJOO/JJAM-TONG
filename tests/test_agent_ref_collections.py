"""Exact reference and collection tick selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentRefCollectionsTest(unittest.TestCase):
    scope = Scope("atlas", "lab", "relay", "b3", 17)
    pairs = frozenset({("north", 1), ("south", 7)})

    def row(self, ref, tick):
        return dict(scope=self.scope, source="journal", originalRef=ref,
                    version="v4", collectedAt=tick)

    def read(self, rows, pairs=pairs, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope, coverage="complete",
                                    expected_ref_collections=pairs, **options)

    def test_swapped_ticks_do_not_consume_limit_or_affect_order(self):
        rows = [self.row("north", 7), self.row("south", 1),
                self.row("north", 1), self.row("south", 7)]
        selected = self.read(rows, limit=2)
        self.assertEqual(selected["status"], "complete")
        self.assertEqual([(r["originalRef"], r["collectedAt"]) for r in selected["records"]],
                         [("north", 1), ("south", 7)])
        latest = self.read(rows, newest_first=True, limit=1)
        self.assertEqual(latest["status"], "truncated")
        self.assertEqual(latest["records"][0]["originalRef"], "south")

    def test_intersection_and_empty_result(self):
        rows = [self.row("north", 1), self.row("north", 7), self.row("south", 7)]
        selected = self.read(rows, set(self.pairs) | {("north", 7)},
                             expected_refs={"north"}, expected_collection_ticks={7})
        self.assertEqual([r["originalRef"] for r in selected["records"]], ["north"])
        self.assertEqual(selected["records"][0]["collectedAt"], 7)
        empty = self.read(rows, expected_ref="north", expected_collection_ticks={7})
        self.assertEqual(empty["status"], "no-data")
        self.assertEqual(empty["records"], [])

    def test_missing_or_invalid_fields_preserve_gaps(self):
        undated = self.row("south", 7)
        del undated["collectedAt"]
        result = self.read([undated, self.row("north", True), self.row(None, 1)])
        self.assertEqual(result["records"], [])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown", "missing-origin"])

    def test_authorization_precedes_validation_and_scan(self):
        denied = query_agent_evidence(None, {}, self.scope, expected_ref_collections=set())
        self.assertEqual(denied, {"status": "authorization-restricted", "records": []})

    def test_invalid_pairs_rejected_before_scan(self):
        for pairs in (set(), [("north", 1)], {"ab"}, {("north",)}, {("north", 1, 2)},
                      {(" ", 1)}, {(1, 1)}, {("north", True)}, {("north", 1.0)}, {("north", "1")}):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
