"""Per-source collection ordering for synthetic evidence in #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourcesNewestTest(unittest.TestCase):
    def read(self, **options):
        scope = Scope("bay", "east", "fleet", "b2", 5)
        samples = [("log", None), ("map", 1), ("log", 8), ("map", 4),
                   ("log", 8), ("map", 3), ("log", 9)]
        rows = (dict(scope=scope, source=name, originalRef=str(i), version="2",
                     collectedAt=tick) for i, (name, tick) in enumerate(samples))
        return query_agent_sources(rows, {scope: True}, scope, limit=2,
                                   source_coverage={"log": "complete", "map": "complete"},
                                   **options)

    def test_independent_limits_stable_ties_and_missing_time(self):
        result = self.read(newest_first=True, source_limits={"log": 3, "map": 1})
        log, chart = result["sources"]["log"], result["sources"]["map"]
        self.assertEqual(result["status"], "truncated")
        self.assertEqual([r["originalRef"] for r in log["records"]], ["6", "2"])
        self.assertEqual(log["gaps"], ["freshness-unknown"])
        self.assertEqual([r["collectedAt"] for r in chart["records"]], [4])
        self.assertEqual(chart["gaps"], [])

    def test_default_preserves_input_order_and_undated_rows(self):
        sources = self.read()["sources"]
        self.assertEqual([r["collectedAt"] for r in sources["log"]["records"]], [None, 8])
        self.assertEqual([r["collectedAt"] for r in sources["map"]["records"]], [1, 4])

    def test_revoked_sources_are_excluded(self):
        grants = {"log": False, "map": True}
        result = self.read(newest_first=True, source_grants=grants)
        self.assertEqual(list(result["sources"]), ["map"])
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        grants["map"] = False
        self.assertEqual(self.read(newest_first=True, source_grants=grants),
                         {"status": "authorization-restricted", "records": []})
