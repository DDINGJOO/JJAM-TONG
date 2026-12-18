"""Source-specific version and reference pairs for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceVersionRefsTest(unittest.TestCase):
    scope = Scope("atlas", "test", "map", "build-3", 8)
    east = dict(scope=scope, source="east", originalRef="A", version="1", collectedAt=4)
    west = dict(east, source="west", version="2")
    pairs = {"east": {("1", "A"), ("2", "B")}, "west": frozenset({("2", "A")})}

    def read(self, rows, pairs=pairs, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"east": "complete", "west": "complete"},
                                   source_version_refs=pairs, **options)

    def test_crossed_pairs_do_not_consume_source_limits(self):
        rows = [dict(self.east, version="2"), self.east, self.west, dict(self.west, version="1")]
        sources = self.read(rows, limit=1)["sources"]
        for key, version in (("east", "1"), ("west", "2")):
            self.assertEqual(sources[key]["status"], "partial")
            self.assertEqual(sources[key]["gaps"], ["version-mismatch"])
            self.assertEqual([r["version"] for r in sources[key]["records"]], [version])

    def test_existing_filters_intersect_with_pairs(self):
        options = dict(source_refs={"east": "B", "west": "A"},
                       source_version_sets={"east": {"2"}, "west": {"1"}})
        sources = self.read([self.east, self.west], **options)["sources"]
        self.assertEqual(sources["east"]["status"], "no-data")
        self.assertEqual(sources["west"]["records"], [])
        self.assertEqual(sources["west"]["gaps"], ["version-mismatch"])
        self.assertEqual(self.read([dict(self.east, originalRef="C")])["status"], "no-data")

    def test_missing_origin_and_restricted_source(self):
        result = self.read([dict(self.east, version=None), self.west],
                           {"east": self.pairs["east"]}, source_grants={"east": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["east"])
        self.assertEqual(result["sources"]["east"]["gaps"], ["missing-origin"])
        self.assertEqual(result["sources"]["east"]["records"], [])
        self.assertEqual(self.read(None, {}, source_grants={})["status"], "authorization-restricted")

    def test_invalid_or_missing_pairs_fail_before_scan(self):
        for pairs in ({"1"}, {"east": self.pairs["east"]}, dict(self.pairs, west=set()),
                      dict(self.pairs, west=[("2", "A")]), dict(self.pairs, west={("2", " ")})):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
