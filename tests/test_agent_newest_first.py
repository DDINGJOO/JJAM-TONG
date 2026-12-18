"""Synthetic collection ordering for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentNewestFirstTest(unittest.TestCase):
    scope = Scope("lab", "west", "catalog", "b7", 3)

    def read(self, ticks, **options):
        rows = (dict(scope=self.scope, source="archive", originalRef=f"ref/{i}",
                     version="7", collectedAt=tick) for i, tick in enumerate(ticks))
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", **options)

    def test_late_newest_and_stable_ties_across_limit(self):
        result = self.read([1, 5, 5, 9, 5, 11, None], newest_first=True,
                           limit=3, as_of=10, max_age=10)
        self.assertEqual([r["originalRef"] for r in result["records"]],
                         ["ref/3", "ref/1", "ref/2"])
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["gaps"], ["freshness-unknown", "not-yet-collected"])

    def test_unknown_ticks_do_not_consume_limit(self):
        result = self.read([None, True, "9", 4], newest_first=True, limit=1)
        self.assertEqual([r["collectedAt"] for r in result["records"]], [4])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown"])

    def test_default_keeps_undated_and_input_order(self):
        result = self.read([None, 2, 8], limit=2)
        self.assertEqual([r["collectedAt"] for r in result["records"]], [None, 2])

    def test_denied_before_scan(self):
        result = query_agent_evidence(None, {}, self.scope, newest_first=True)
        self.assertEqual(result, {"status": "authorization-restricted", "records": []})
