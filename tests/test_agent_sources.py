"""Synthetic source coverage at a single authorized point for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourcesTest(unittest.TestCase):
    scope = Scope("press", "north", "print", "r7", 3)
    row = dict(scope=scope, source="queue", originalRef="job/2", version="1", collectedAt=4)

    def read(self, rows, coverage):
        return query_agent_sources(iter(rows), {self.scope: True}, self.scope,
                                   source_coverage=coverage, limit=1)

    def test_confirmed_empty_missing_and_unknown_are_distinct(self):
        other = dict(self.row, scope=self.scope._replace(build="r8"))
        result = self.read([other, dict(self.row, source="excluded")],
                           {"queue": "complete", "events": "missing", "index": None})
        self.assertEqual(result["status"], "partial")
        sources = result["sources"]
        self.assertEqual(set(sources), {"queue", "events", "index"})
        self.assertEqual(sources["queue"]["status"], "no-data")
        self.assertEqual(sources["events"]["gaps"], ["missing"])
        self.assertEqual(sources["index"]["gaps"], ["unknown"])
        self.assertEqual(self.read([], {"events": "complete"})["status"], "no-data")

    def test_independent_limits_and_gaps(self):
        rows = [self.row, dict(self.row, originalRef="job/3"),
                dict(self.row, source="stock"), dict(self.row, version="")]
        result = self.read(rows, {"queue": "complete", "stock": "complete"})
        self.assertEqual(result["status"], "truncated")
        queue = result["sources"]["queue"]
        self.assertEqual([r["originalRef"] for r in queue["records"]], ["job/2"])
        self.assertEqual(queue["gaps"], ["missing-origin"])
        self.assertEqual(result["sources"]["stock"]["status"], "complete")

    def test_unknown_origin_prevents_confirming_empty(self):
        result = self.read([dict(self.row, source=None)], {"a": "complete", "b": "complete"})
        for source in result["sources"].values():
            self.assertEqual(source["status"], "partial")
            self.assertEqual(source["gaps"], ["missing-origin"])

    def test_grant_precedes_request_validation_and_scan(self):
        denied = query_agent_sources(None, {self.scope: 1}, self.scope, source_coverage={})
        self.assertEqual(denied, {"status": "authorization-restricted", "records": []})
        for coverage in ({}, {" ": "complete"}, {str(i): "complete" for i in range(17)}):
            with self.assertRaises(ValueError):
                self.read([], coverage)
