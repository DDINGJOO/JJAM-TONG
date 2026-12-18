"""Per-source evidence kind and original version selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentKindVersionsTest(unittest.TestCase):
    scope = Scope("lab", "sandbox", "dispatch", "b7", 9)
    first = dict(scope=scope, source="first", originalRef="R", kind="observed",
                 version="v1", collectedAt=2)
    second = dict(first, source="second", kind="candidate")
    pairs = {"first": {("observed", "v1"), ("candidate", "v2")},
             "second": frozenset({("candidate", "v1")})}

    def read(self, rows, pairs=pairs, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"first": "complete", "second": "complete"},
                                   source_kind_versions=pairs, **options)

    def test_crossed_pairs_neither_take_slots_nor_cause_truncation(self):
        rows = [dict(self.first, version="v2", collectedAt=7),
                dict(self.first, kind="candidate", collectedAt=6),
                dict(self.second, kind="observed", collectedAt=5), self.first, self.second]
        for newest in (False, True):
            result = self.read(rows, limit=1, newest_first=newest, source_include_kind={"first": True})
            self.assertEqual(result["status"], "complete")
            for source in result["sources"].values():
                self.assertEqual([r["collectedAt"] for r in source["records"]], [2])
            self.assertEqual(result["sources"]["first"]["records"][0]["kind"], "observed")
            self.assertNotIn("kind", result["sources"]["second"]["records"][0])

    def test_intersection_preserves_empty_and_version_gap(self):
        rows = [self.first, dict(self.first, kind="candidate", version="v2"), self.second]
        result = self.read(rows, source_kind_refs={"first": {("candidate", "R")},
                                                   "second": {("observed", "R")}},
                           source_version_sets={"first": {"v1"}, "second": {"v1"}})
        first = result["sources"]["first"]
        self.assertEqual(first["records"], [])
        self.assertEqual(first["gaps"], ["version-mismatch"])
        self.assertEqual(result["sources"]["second"]["status"], "no-data")
        self.assertEqual(self.read([dict(self.first, version="v2")])["status"], "no-data")

    def test_missing_fields_and_restricted_sources(self):
        rows = [dict(self.first, version=None), dict(self.first, kind=None), self.second]
        result = self.read(rows, {"first": self.pairs["first"]}, source_grants={"first": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["first"])
        first = result["sources"]["first"]
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["gaps"], ["kind-unknown", "missing-origin"])
        self.assertEqual(first["records"], [])
        self.assertEqual(self.read(None, [], source_grants={})["status"], "authorization-restricted")

    def test_invalid_pairs_fail_before_scan(self):
        for pairs in ([], {"first": self.pairs["first"]}, *(
                dict(self.pairs, second=value) for value in
                (set(), [("candidate", "v1")], {"ab"}, {("observed",)}, {("other", "v1")},
                 {("observed", " ")}, {("candidate", 2)}))):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
