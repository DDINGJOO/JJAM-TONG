"""Synthetic stale evidence selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence, query_agent_sources


class AgentStaleOnlyTest(unittest.TestCase):
    scope = Scope("lab", "north", "meter", "b3", 7)

    def row(self, tick, source="probe"):
        return dict(scope=self.scope, source=source, originalRef=f"sample/{tick}",
                    version="3", collectedAt=tick)

    def read(self, ticks, **options):
        return query_agent_evidence([self.row(tick) for tick in ticks],
                                    {self.scope: True}, self.scope, coverage="complete",
                                    as_of=12, max_age=3, stale_only=True, limit=1, **options)

    def test_only_older_records_count_toward_limit(self):
        result = self.read([9, None, 8, 12, 13])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown", "not-yet-collected", "stale"])
        self.assertEqual([(r["collectedAt"], r["freshness"]) for r in result["records"]],
                         [(8, "stale")])
        newest = self.read([4, 11, 8, 9], newest_first=True)
        self.assertEqual(newest["status"], "truncated")
        self.assertEqual(newest["records"][0]["collectedAt"], 8)

    def test_no_match_and_unknown_age(self):
        result = self.read([9, 12])
        self.assertEqual(result["status"], "no-data")
        self.assertEqual(result["records"], [])
        unknown = self.read([None, False])
        self.assertEqual(unknown["status"], "partial")
        self.assertEqual(unknown["gaps"], ["freshness-unknown"])
        self.assertEqual(unknown["records"], [])

    def test_authorized_source_windows(self):
        rows = [self.row(9, name) for name in ("probe", "archive", "hidden")]
        result = query_agent_sources(
            rows, {self.scope: True}, self.scope, stale_only=True, as_of=12,
            source_coverage={name: "complete" for name in ("probe", "archive", "hidden")},
            source_grants={"probe": True, "archive": True},
            source_max_age={"probe": 2, "archive": 3}, source_fresh_only={"hidden": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(set(result["sources"]), {"probe", "archive"})
        self.assertEqual(result["sources"]["probe"]["records"][0]["collectedAt"], 9)
        self.assertEqual(result["sources"]["archive"]["status"], "no-data")

    def test_reject_invalid_filters_after_authorization_before_scan(self):
        coverage = {"probe": "complete"}
        for query, params in ((query_agent_evidence, {}), (query_agent_sources,
                                                          {"source_coverage": coverage})):
            denied = query([None], {}, self.scope, stale_only=True, **params)
            self.assertEqual(denied, {"status": "authorization-restricted", "records": []})
            for options in ({}, {"as_of": 12}, {"max_age": 2},
                            {"as_of": 12, "max_age": 2, "fresh_only": True}):
                with self.subTest(query=query.__name__, options=options), self.assertRaises(ValueError):
                    query([None], {self.scope: True}, self.scope, stale_only=True, **params, **options)
        with self.assertRaises(ValueError):
            query_agent_sources([None], {self.scope: True}, self.scope, source_coverage=coverage,
                                stale_only=True, source_fresh_only={"probe": True},
                                as_of=12, source_max_age={"probe": 2})
