"""Source-specific collection ages at one synthetic point for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceAgeTest(unittest.TestCase):
    scope = Scope("mill", "east", "packing", "b3", 2)
    row = dict(scope=scope, source="scale", originalRef="weigh/4", version="1", collectedAt=5)
    ages = {"scale": 3, "belt": 2}

    def read(self, rows, **kwargs):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"scale": "complete", "belt": "complete"},
                                   limit=1, **kwargs)

    def test_same_collection_at_and_beyond_limits(self):
        rows = [self.row, dict(self.row, source="belt", originalRef="speed/7")]
        result = self.read(rows, as_of=8, source_max_age=self.ages)
        self.assertEqual(result["status"], "partial")
        scale, belt = result["sources"]["scale"], result["sources"]["belt"]
        self.assertEqual(scale["records"][0]["freshness"], "fresh")
        self.assertEqual(scale["gaps"], [])
        self.assertEqual(belt["records"][0]["freshness"], "stale")
        self.assertEqual(belt["gaps"], ["stale"])
        self.assertEqual(self.read(rows, as_of=8, max_age=3),
                         self.read(rows, as_of=8, source_max_age={"scale": 3, "belt": 3}))

    def test_missing_or_invalid_limits_fail_before_scan_even_for_empty_sources(self):
        for ages in ({"scale": 3}, 3, {"scale": 0, "belt": -1},
                     {"scale": True, "belt": 3}, {"scale": 0, "belt": 1.5}):
            with self.subTest(ages=ages), self.assertRaises(ValueError):
                self.read(None, as_of=8, source_max_age=ages)
        for options in ({}, {"as_of": True}, {"as_of": 8, "max_age": 3}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.read(None, source_max_age=self.ages, **options)

    def test_visible_zero_limit_and_stale_gap_beyond_record_limit(self):
        rows = [self.row, dict(self.row, collectedAt=4), dict(self.row, source="belt")]
        result = self.read(rows, as_of=5, source_max_age={"scale": 0},
                           source_grants={"scale": True})
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["scale"])
        scale = result["sources"]["scale"]
        self.assertEqual([row["freshness"] for row in scale["records"]], ["fresh"])
        self.assertEqual(scale["gaps"], ["stale"])
