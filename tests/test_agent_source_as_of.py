"""Synthetic source replay cutoffs for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceAsOfTest(unittest.TestCase):
    scope = Scope("lab", "west", "ledger", "build-2", 1)
    coverage = dict.fromkeys(("audit", "feed", "index"), "complete")

    def query(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, **options)

    def test_visibility_and_freshness_use_earlier_tick(self):
        rows = [dict(scope=self.scope, source=key, collectedAt=tick,
                     originalRef=f"ref/{tick}", version="v2")
                for key in self.coverage for tick in (7, 6, 4, 3)]
        sources = self.query(rows, as_of=6, source_as_of={"audit": 4, "feed": 8},
                             source_max_age=dict.fromkeys(self.coverage, 0),
                             fresh_only=True, limit=1)["sources"]
        for key, cutoff in (("audit", 4), ("feed", 6), ("index", 6)):
            self.assertEqual([r["collectedAt"] for r in sources[key]["records"]], [cutoff])
            self.assertEqual(sources[key]["gaps"], ["not-yet-collected", "stale"])

    def test_validate_bounds_before_scan(self):
        with self.assertRaises(ValueError):
            self.query(None, source_as_of={})
        for bounds in ([], {"feed": None}, {"feed": True}, {"feed": 2.5}):
            with self.assertRaises(ValueError):
                self.query(None, as_of=6, max_age=2, source_as_of=bounds)
        for lower in (dict(collected_since=5), dict(source_collected_since={"feed": 5})):
            with self.assertRaises(ValueError):
                self.query(None, as_of=6, max_age=2, source_as_of={"feed": 4}, **lower)

    def test_equal_bounds_and_denied_sources(self):
        result = self.query([], as_of=6, max_age=2, source_grants={"feed": True},
                            source_as_of={"audit": False, "feed": 4}, collected_since=4)
        self.assertEqual(list(result["sources"]), ["feed"])
        self.assertEqual(result["sources"]["feed"]["status"], "no-data")
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.query(None, source_grants={}, source_as_of=[]),
                         {"status": "authorization-restricted", "records": []})
