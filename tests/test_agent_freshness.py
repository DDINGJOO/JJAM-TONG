"""Synthetic collection ticks for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentFreshnessTest(unittest.TestCase):
    scope = Scope("studio", "west", "video", "v3", 2)

    def row(self, tick):
        return dict(scope=self.scope, source="catalog", originalRef=f"entry/{tick}",
                    version="3", collectedAt=tick)

    def read(self, *rows, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", **options)

    def test_inclusive_age_and_collection_boundaries(self):
        result = self.read(self.row(6), self.row(7), self.row(10), as_of=10, max_age=3)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["stale"])
        self.assertEqual([row["freshness"] for row in result["records"]],
                         ["stale", "fresh", "fresh"])

    def test_future_reference_does_not_consume_limit(self):
        result = self.read(self.row(11), self.row(10), as_of=10, max_age=0, limit=1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["not-yet-collected"])
        self.assertEqual([row["originalRef"] for row in result["records"]], ["entry/10"])

    def test_missing_time_and_foreign_scope(self):
        missing = self.row(4)
        del missing["collectedAt"]
        other = dict(self.row(12), scope=self.scope._replace(build="v4"))
        result = self.read(other, missing, self.row(True), as_of=10, max_age=2)
        self.assertEqual(result["gaps"], ["freshness-unknown"])
        self.assertEqual([row["freshness"] for row in result["records"]], ["unknown"] * 2)

    def test_grant_precedes_policy_validation(self):
        for options in (dict(as_of=10), dict(max_age=3), dict(as_of=True, max_age=0),
                        dict(as_of=10, max_age=False), dict(as_of=10, max_age=-1)):
            with self.assertRaises(ValueError):
                self.read(**options)
        denied = query_agent_evidence([self.row(12)], {}, self.scope, as_of=10)
        self.assertEqual(denied, {"status": "authorization-restricted", "records": []})
