"""Synthetic per-source collection windows for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceSinceTest(unittest.TestCase):
    scope = Scope("lab", "east", "catalog", "build-8", 1)
    coverage = {"stream": "complete", "snapshot": "complete"}

    def query(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, **options)

    def rows(self):
        return [dict(scope=self.scope, source=source, originalRef=f"ref/{tick}",
                     version="v8", collectedAt=tick)
                for tick in (2, 3, 4, 5) for source in self.coverage]

    def test_later_bound_excluded_before_each_limit(self):
        result = self.query(self.rows(), as_of=5, max_age=3, collected_since=3,
                            source_collected_since={"stream": 4, "snapshot": 2}, limit=1)
        stream, snapshot = (result["sources"][key] for key in self.coverage)
        self.assertEqual(stream["records"][0]["collectedAt"], 5)
        self.assertEqual(stream["status"], "complete")
        self.assertEqual(snapshot["records"][0]["collectedAt"], 4)
        self.assertEqual(snapshot["status"], "truncated")

    def test_unlisted_source_keeps_existing_window(self):
        for shared, first in ((None, 2), (3, 4)):
            result = self.query(self.rows(), as_of=5, source_max_age=dict.fromkeys(self.coverage, 3),
                                collected_since=shared, source_collected_since={"stream": 4})
            sources = result["sources"]
            self.assertEqual([r["collectedAt"] for r in sources["stream"]["records"]], [5])
            self.assertEqual(sources["snapshot"]["records"][0]["collectedAt"], first)

    def test_validate_before_scan_only_for_granted_sources(self):
        for bounds in ([], {"stream": True}, {"stream": None}, {"stream": 6}):
            with self.assertRaises(ValueError):
                self.query(None, as_of=5, max_age=3, source_collected_since=bounds)
        with self.assertRaises(ValueError):
            self.query(None, source_collected_since={"snapshot": 1})
        result = self.query(self.rows(), as_of=5, max_age=3, source_grants={"stream": True},
                            source_collected_since={"stream": 5, "snapshot": 6})
        self.assertEqual(list(result["sources"]), ["stream"])
        self.assertEqual(result["sources"]["stream"]["status"], "no-data")
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.query(None, source_grants={}, source_collected_since=[]),
                         {"status": "authorization-restricted", "records": []})
