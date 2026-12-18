"""Exact collection ticks per source at one synthetic build point for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceCollectionTicksTest(unittest.TestCase):
    scope = Scope("orchard", "lab", "press", "b5", 1)
    coverage = {"meter": "complete", "ledger": "complete"}
    ticks = {"meter": {1, 5}, "ledger": frozenset({3})}

    def read(self, rows, ticks, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage,
                                   source_collection_ticks=ticks, **options)

    def rows(self):
        return [dict(scope=self.scope, source=source, originalRef="run", version="v2",
                     collectedAt=tick) for source in self.coverage for tick in (1, 3, 5)]

    def test_disjoint_ticks_precede_order_and_limits(self):
        groups = self.read(self.rows(), self.ticks, limit=2)["sources"]
        self.assertEqual([r["collectedAt"] for r in groups["meter"]["records"]], [1, 5])
        self.assertEqual([r["collectedAt"] for r in groups["ledger"]["records"]], [3])
        limited = self.read(self.rows(), self.ticks, newest_first=True, limit=1)["sources"]
        self.assertEqual(limited["meter"]["status"], "truncated")
        self.assertEqual(limited["meter"]["records"][0]["collectedAt"], 5)
        self.assertEqual(limited["ledger"]["status"], "complete")
        self.assertEqual(limited["ledger"]["records"][0]["collectedAt"], 3)

    def test_window_intersection_and_empty_result(self):
        groups = self.read(self.rows(), self.ticks, collected_since=1, as_of=5,
                           max_age=4, source_as_of={"meter": 4})["sources"]
        self.assertEqual(groups["meter"]["records"], [])
        self.assertEqual(groups["meter"]["gaps"], ["not-yet-collected"])
        self.assertEqual([r["collectedAt"] for r in groups["ledger"]["records"]], [3])
        empty = self.read(self.rows(), {"meter": {2}, "ledger": {4}})
        self.assertEqual(empty["status"], "no-data")

    def test_undated_and_denied_rows(self):
        rows = self.rows()
        rows[0].pop("collectedAt")
        rows[1]["collectedAt"] = True
        result = self.read(rows, {"meter": {1}}, source_grants={"meter": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["meter"])
        meter = result["sources"]["meter"]
        self.assertEqual(meter["records"], [])
        self.assertEqual(meter["gaps"], ["freshness-unknown"])
        self.assertEqual(meter["status"], "partial")
        self.assertEqual(self.read(None, {}, source_grants={}),
                         {"status": "authorization-restricted", "records": []})

    def test_validation_before_scan(self):
        invalid = [{1}, {"meter": {1}}]
        invalid.extend(dict(self.ticks, ledger=value)
                       for value in (None, set(), [3], {True}, {3.0}, {3, "5"}))
        for ticks in invalid:
            with self.subTest(ticks=ticks), self.assertRaises(ValueError):
                self.read(None, ticks)
