"""Fresh references across authorized synthetic sources for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourcesFreshTest(unittest.TestCase):
    scope = Scope("port", "west", "routing", "b7", 4)

    def read(self, samples, **options):
        rows = (dict(scope=self.scope, source=name, originalRef=f"ref/{tick}",
                     version="1", collectedAt=tick) for name, tick in samples)
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"pier": "complete", "dock": "complete"},
                                   fresh_only=True, limit=1, **options)

    def test_per_source_boundary_and_gaps_after_limit(self):
        samples = [("pier", 6), ("dock", 7), ("pier", 7), ("pier", None), ("pier", 11)]
        result = self.read(samples, as_of=10, source_max_age={"pier": 3, "dock": 2})
        self.assertEqual(result["status"], "partial")
        pier, dock = result["sources"]["pier"], result["sources"]["dock"]
        self.assertEqual([row["collectedAt"] for row in pier["records"]], [7])
        self.assertEqual(pier["gaps"], ["freshness-unknown", "not-yet-collected", "stale"])
        self.assertEqual(dock["records"], [])
        self.assertEqual(dock["status"], "partial")
        self.assertEqual(dock["gaps"], ["stale"])

    def test_shared_window_counts_only_fresh_rows(self):
        samples = [("dock", None), ("pier", 8), ("dock", 10), ("pier", 9), ("pier", 10)]
        result = self.read(samples, as_of=10, max_age=1)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["sources"]["pier"]["records"][0]["collectedAt"], 9)
        self.assertEqual(result["sources"]["dock"]["status"], "partial")
        self.assertEqual(result["sources"]["dock"]["records"][0]["collectedAt"], 10)

    def test_revocation_precedes_window_validation(self):
        grants = {"pier": True, "dock": False}
        result = self.read([("pier", 10), ("dock", 10)], as_of=10,
                           source_grants=grants, source_max_age={"pier": 0})
        self.assertEqual(list(result["sources"]), ["pier"])
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        grants["pier"] = False
        self.assertEqual(self.read([], source_grants=grants),
                         {"status": "authorization-restricted", "records": []})

    def test_window_required_before_scan(self):
        for options in ({}, {"as_of": 10}, {"max_age": 0}, {"as_of": 10, "max_age": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.read([None], **options)
