"""Selective collection ordering across synthetic evidence sources for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceNewestFirstTest(unittest.TestCase):
    scope = Scope("lab", "west", "archive", "b7", 4)
    coverage = {"journal": "complete", "catalog": "complete"}

    def query(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, **options)

    def rows(self):
        return [dict(scope=self.scope, source=source, originalRef=ref,
                     version="7", collectedAt=tick)
                for ref, tick in (("a", None), ("b", 3), ("c", 6), ("d", 6), ("e", 8))
                for source in self.coverage]

    def test_select_before_limit_and_preserve_input_order_elsewhere(self):
        result = self.query(self.rows(), limit=3, source_limits={"journal": 2, "catalog": 4},
                            source_newest_first={"journal": True})
        self.assertEqual(result["status"], "truncated")
        journal, catalog = (result["sources"][key] for key in self.coverage)
        self.assertEqual([r["originalRef"] for r in journal["records"]], ["e", "c"])
        self.assertEqual([r["originalRef"] for r in catalog["records"]], ["a", "b", "c"])
        self.assertEqual(journal["gaps"], ["freshness-unknown"])

    def test_false_and_omitted_flags_keep_shared_order_and_exclude_undated(self):
        result = self.query(self.rows(), newest_first=True, source_newest_first={"catalog": False})
        for key in self.coverage:
            source = result["sources"][key]
            self.assertEqual([r["originalRef"] for r in source["records"]], ["e", "c", "d", "b"])
            self.assertEqual(source["status"], "partial")
            self.assertEqual(source["gaps"], ["freshness-unknown"])

    def test_validate_only_authorized_flags_before_scan(self):
        for flags in ([], {"journal": 1}, {"catalog": None}, {"journal": "true"}):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.query(None, newest_first=True, source_newest_first=flags)
        result = self.query(self.rows(), source_grants={"catalog": True},
                            source_newest_first={"journal": 1, "catalog": True})
        self.assertEqual(list(result["sources"]), ["catalog"])
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(result["sources"]["catalog"]["records"][0]["originalRef"], "e")
        self.assertEqual(self.query(None, source_grants={}, source_newest_first=[]),
                         {"status": "authorization-restricted", "records": []})
