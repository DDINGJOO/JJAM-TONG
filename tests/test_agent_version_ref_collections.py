"""Exact version, reference and collection tick selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence, query_agent_sources


class AgentVersionRefCollectionsTest(unittest.TestCase):
    scope = Scope("valley", "lab", "meter", "rev5", 12)
    triples = frozenset({("v1", "x", 3), ("v1", "y", 9), ("v2", "x", 9)})

    def row(self, version, ref, tick, source="east"):
        return dict(scope=self.scope, source=source, version=version,
                    originalRef=ref, collectedAt=tick)

    def read(self, rows, triples=triples, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope, coverage="complete",
                                    expected_version_ref_collections=triples, **options)

    def sources(self, rows, filters, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"east": "complete", "west": "complete"},
                                   source_version_ref_collections=filters, **options)

    def test_every_pair_matches_but_the_triple_must_match_before_limit(self):
        rows = [self.row("v1", "x", 9), self.row("v1", "x", 3), self.row("v2", "x", 9)]
        result = self.read(rows, limit=2)
        self.assertEqual(result["status"], "complete")
        self.assertEqual([(r["version"], r["collectedAt"]) for r in result["records"]],
                         [("v1", 3), ("v2", 9)])
        self.assertEqual(self.read(rows, expected_collection_ticks={9},
                                   expected_versions={"v1"})["gaps"], ["version-mismatch"])
        self.assertEqual(self.read(rows, expected_refs={"y"})["status"], "no-data")

    def test_source_specific_triples(self):
        rows = [self.row("v1", "x", tick, source)
                for source in ("east", "west") for tick in (9, 3)]
        groups = self.sources(rows, {"east": self.triples, "west": {("v1", "x", 9)}},
                              newest_first=True, limit=1)["sources"]
        for source, tick in (("east", 3), ("west", 9)):
            self.assertEqual(groups[source]["status"], "complete")
            self.assertEqual(groups[source]["records"][0]["collectedAt"], tick)

    def test_missing_data_and_restricted_source(self):
        rows = [self.row(None, "x", 3), self.row("v1", "x", True),
                self.row("v1", "y", None), self.row("v1", "x", 3, "west")]
        result = self.sources(rows, {"east": self.triples}, source_grants={"east": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["east"])
        east = result["sources"]["east"]
        self.assertEqual(east["status"], "partial")
        self.assertEqual(east["gaps"], ["freshness-unknown", "missing-origin"])
        self.assertEqual(east["records"], [])

    def test_authorization_precedes_validation_and_scan(self):
        denied = {"status": "authorization-restricted", "records": []}
        self.assertEqual(query_agent_evidence(None, {}, self.scope,
                                              expected_version_ref_collections=set()), denied)
        self.assertEqual(self.sources(None, set(), source_grants={}), denied)

    def test_invalid_filters_fail_before_scan(self):
        for bad in (set(), list(self.triples), {"abc"}, {("v1", "x")}, {(" ", "x", 3)},
                    {("v1", None, 3)}, {("v1", "x", True)}, {("v1", "x", 3.0)}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.read(None, bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.sources(None, {"east": self.triples, "west": bad})
        for bad in (self.triples, {"east": self.triples}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.sources(None, bad)
