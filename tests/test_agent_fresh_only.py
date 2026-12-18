"""Synthetic fresh-only queries for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentFreshOnlyTest(unittest.TestCase):
    scope = Scope("lab", "east", "index", "b2", 5)

    def read(self, ticks, **options):
        rows = [dict(scope=self.scope, source="ledger", originalRef=f"item/{tick}",
                     version="2", collectedAt=tick) for tick in ticks]
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", fresh_only=True, **options)

    def test_filter_before_limit_and_keep_late_gaps(self):
        result = self.read([6, 7, 10, None, 11], as_of=10, max_age=3, limit=2)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown", "not-yet-collected", "stale"])
        self.assertEqual([row["collectedAt"] for row in result["records"]], [7, 10])
        self.assertEqual(self.read([7, 10], as_of=10, max_age=3, limit=1)["status"],
                         "truncated")

    def test_no_fresh_rows_remains_partial(self):
        result = self.read([True, 9], as_of=10, max_age=0)
        self.assertEqual(result["records"], [])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown", "stale"])

    def test_window_required_after_authorization(self):
        for options in ({}, {"as_of": 10}, {"max_age": 0}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.read([], **options)
        denied = query_agent_evidence([], {}, self.scope, fresh_only=True)
        self.assertEqual(denied, {"status": "authorization-restricted", "records": []})
