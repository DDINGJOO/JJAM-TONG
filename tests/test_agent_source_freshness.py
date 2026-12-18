"""Selective freshness filtering across synthetic sources for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceFreshnessTest(unittest.TestCase):
    scope = Scope("lab", "north", "ledger", "b3", 1)
    coverage = {"events": "complete", "index": "complete"}

    def query(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, **options)

    def rows(self):
        return [dict(scope=self.scope, source=name, originalRef=f"ref/{tick}",
                     version="3", collectedAt=tick)
                for name in self.coverage for tick in (5, None, 8)]

    def test_only_selected_source_filters_before_limit_and_preserves_gaps(self):
        result = self.query(self.rows(), as_of=10, max_age=2, source_limits={"events": 1, "index": 3},
                            source_fresh_only={"events": True})
        self.assertEqual(result["status"], "partial")
        events, index = (result["sources"][key] for key in self.coverage)
        self.assertEqual([r["collectedAt"] for r in events["records"]], [8])
        self.assertEqual([r["freshness"] for r in index["records"]], ["stale", "unknown", "fresh"])
        for source in (events, index):
            self.assertEqual(source["gaps"], ["freshness-unknown", "stale"])

    def test_false_cannot_relax_shared_filter(self):
        result = self.query(self.rows(), as_of=10, source_max_age={"events": 1, "index": 2},
                            fresh_only=True, source_fresh_only={"events": False})
        self.assertEqual(result["sources"]["events"]["records"], [])
        self.assertEqual(result["sources"]["events"]["status"], "partial")
        self.assertEqual([r["collectedAt"] for r in result["sources"]["index"]["records"]], [8])

    def test_validate_before_scanning_only_for_authorized_sources(self):
        for flags in ([], {"events": 1}, {"index": None}, {"events": "true"}):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.query(None, as_of=10, max_age=2, source_fresh_only=flags)
        with self.assertRaises(ValueError):
            self.query(None, source_fresh_only={"index": True})
        result = self.query(self.rows(), source_grants={"index": True},
                            source_fresh_only={"events": 1, "index": False})
        self.assertEqual(list(result["sources"]), ["index"])
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.query(None, source_grants={}, source_fresh_only=[]),
                         {"status": "authorization-restricted", "records": []})
