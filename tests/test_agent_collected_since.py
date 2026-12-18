"""Synthetic incremental collection reads for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence, query_agent_sources


class AgentCollectedSinceTest(unittest.TestCase):
    scope = Scope("lab", "west", "ledger", "build-2", 1)
    grants = {scope: True}
    coverage = {"archive": "complete", "index": "complete"}

    def row(self, tick, source="archive"):
        return dict(scope=self.scope, source=source, originalRef=f"ref/{tick}",
                    version="v2", collectedAt=tick)

    def test_boundaries_and_missing_time_before_limit(self):
        undated = self.row(2)
        del undated["collectedAt"]
        rows = [self.row(2), self.row(3), undated, self.row(True),
                self.row(4), self.row(6), self.row(7)]
        result = query_agent_evidence(rows, self.grants, self.scope, coverage="complete",
                                      collected_since=3, as_of=6, max_age=2, limit=2)
        self.assertEqual([r["collectedAt"] for r in result["records"]], [4, 6])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown", "not-yet-collected"])

    def test_equal_bounds_exclude_old_rows_without_staleness_gaps(self):
        result = query_agent_evidence([self.row(2), self.row(5)], self.grants, self.scope,
                                      coverage="complete", collected_since=5, as_of=5, max_age=0)
        self.assertEqual(result["status"], "no-data")
        self.assertEqual(result["gaps"], [])

    def test_source_windows_and_revocation(self):
        rows = [self.row(t, source) for source in self.coverage for t in (3, 4, 6)]
        options = dict(source_coverage=self.coverage, collected_since=3, as_of=6,
                       source_max_age={"archive": 2, "index": 0}, fresh_only=True, limit=1)
        result = query_agent_sources(rows, self.grants, self.scope, **options)
        archive, index = (result["sources"][key] for key in self.coverage)
        self.assertEqual(archive["records"][0]["collectedAt"], 4)
        self.assertEqual(archive["status"], "truncated")
        self.assertEqual(index["records"][0]["collectedAt"], 6)
        self.assertEqual(index["gaps"], ["stale"])
        restricted = query_agent_sources(rows, self.grants, self.scope,
                                         source_grants={"archive": True}, **options)
        self.assertEqual(restricted["sources"], {"archive": archive})
        self.assertEqual(restricted["gaps"], ["authorization-restricted"])

    def test_validation_after_grants_before_scan(self):
        for query, kwargs in ((query_agent_evidence, {}),
                              (query_agent_sources, {"source_coverage": self.coverage})):
            denied = query(None, {}, self.scope, collected_since=2, **kwargs)
            self.assertEqual(denied, {"status": "authorization-restricted", "records": []})
            for since, end, age in ((True, 5, 2), (6, 5, 2), (2, None, None), (2, 5, None)):
                with self.assertRaises(ValueError):
                    query(None, self.grants, self.scope, collected_since=since,
                          as_of=end, max_age=age, **kwargs)
