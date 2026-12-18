"""Synthetic multi-kind selection per authorized source for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceKindSetsTest(unittest.TestCase):
    scope = Scope("lab", "west", "relay", "b7", 11)
    coverage = {"journal": "complete", "index": "complete"}
    kinds = {"journal": {"candidate", "observed"}, "index": frozenset({"hypothesis"})}

    def query(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, **options)

    def rows(self):
        return [dict(scope=self.scope, source=source, originalRef=f"{source}/{tick}",
                     version="7", kind=kind, collectedAt=tick)
                for source in self.coverage
                for tick, kind in enumerate(("hypothesis", "candidate", "observed"), 1)]

    def test_selection_precedes_limits_and_ordering(self):
        for newest in (False, True):
            with self.subTest(newest=newest):
                sources = self.query(self.rows(), source_kind_sets=self.kinds,
                                     newest_first=newest, source_limits={"journal": 2, "index": 1},
                                     source_include_kind={"journal": True})["sources"]
                self.assertEqual([r["kind"] for r in sources["journal"]["records"]],
                                 ["observed", "candidate"] if newest else ["candidate", "observed"])
                self.assertEqual(sources["journal"]["status"], "complete")
                self.assertEqual(sources["index"]["status"], "complete")
                self.assertEqual(sources["index"]["records"][0]["originalRef"], "index/1")
                self.assertNotIn("kind", sources["index"]["records"][0])

    def test_intersection_with_shared_or_individual_kind(self):
        for options in (dict(expected_kind="observed"),
                        dict(source_kinds={"journal": "observed", "index": "candidate"})):
            with self.subTest(options=options):
                sources = self.query(self.rows(), source_kind_sets=self.kinds, **options)["sources"]
                self.assertEqual([r["originalRef"] for r in sources["journal"]["records"]],
                                 ["journal/3"])
                self.assertEqual(sources["index"]["status"], "no-data")
                self.assertEqual(sources["index"]["records"], [])

    def test_unknown_kind_preserves_local_gap_after_limit(self):
        rows = self.rows()
        del rows[2]["kind"]
        sources = self.query(rows, source_kind_sets=self.kinds, limit=1)["sources"]
        self.assertEqual(sources["journal"]["status"], "partial")
        self.assertEqual(sources["journal"]["gaps"], ["kind-unknown"])
        self.assertEqual(sources["index"]["gaps"], [])

    def test_only_authorized_sources_require_sets(self):
        result = self.query(self.rows(), source_grants={"index": True},
                            source_kind_sets={"index": {"observed"}})
        self.assertEqual(list(result["sources"]), ["index"])
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.query(None, source_grants={}, source_kind_sets=[])["status"],
                         "authorization-restricted")

    def test_invalid_sets_fail_before_scan(self):
        for sets in ([], {"index": {"observed"}}, *(
                dict(self.kinds, journal=value) for value in
                (set(), "observed", ["candidate"], {"observed", "unknown"}, {1}))):
            with self.subTest(sets=sets), self.assertRaises(ValueError):
                self.query(None, source_kind_sets=sets)
