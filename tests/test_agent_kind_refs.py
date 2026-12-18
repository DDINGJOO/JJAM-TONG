"""Authorized per-source kind and reference pairs for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentKindRefsTest(unittest.TestCase):
    scope = Scope("lab", "stage", "relay", "b6", 8)
    left = dict(scope=scope, source="left", originalRef="A", version="v1",
                kind="observed", collectedAt=2)
    right = dict(left, source="right", kind="candidate")
    pairs = {"left": {("observed", "A"), ("candidate", "B")},
             "right": frozenset({("candidate", "A")})}

    def read(self, rows, pairs=pairs, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"left": "complete", "right": "complete"},
                                   source_kind_refs=pairs, **options)

    def test_crossed_pairs_do_not_consume_limits_or_win_newest(self):
        rows = [dict(self.left, kind="candidate", collectedAt=5),
                dict(self.left, originalRef="B", collectedAt=4),
                dict(self.right, kind="observed", collectedAt=3), self.left, self.right]
        for newest in (False, True):
            result = self.read(rows, newest_first=newest, limit=1, source_include_kind={"left": True})
            self.assertEqual(result["status"], "complete")
            for source in result["sources"].values():
                self.assertEqual([r["collectedAt"] for r in source["records"]], [2])
            self.assertEqual(result["sources"]["left"]["records"][0]["kind"], "observed")
            self.assertNotIn("kind", result["sources"]["right"]["records"][0])

    def test_intersection_can_be_empty(self):
        rows = [self.left, dict(self.left, kind="candidate", originalRef="B"), self.right]
        result = self.read(rows, source_kind_sets={"left": {"candidate"}, "right": {"observed"}},
                           source_ref_sets={"left": {"A"}, "right": {"A"}})
        self.assertEqual(result["status"], "no-data")
        for source in result["sources"].values():
            self.assertEqual(source["records"], [])

    def test_missing_details_remain_partial_and_denied_sources_are_omitted(self):
        rows = [dict(self.left, kind=None), dict(self.left, originalRef=None), self.right]
        result = self.read(rows, {"left": self.pairs["left"]}, source_grants={"left": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["left"])
        left = result["sources"]["left"]
        self.assertEqual(left["status"], "partial")
        self.assertEqual(left["gaps"], ["kind-unknown", "missing-origin"])
        self.assertEqual(left["records"], [])
        self.assertEqual(self.read(None, [], source_grants={})["status"], "authorization-restricted")

    def test_invalid_and_incomplete_mappings_fail_before_scan(self):
        for pairs in ([], {"left": self.pairs["left"]}, *(
                dict(self.pairs, right=value) for value in
                (set(), [("observed", "A")], {"AB"}, {("candidate",)}, {("unknown", "B")},
                 {("observed", " ")}, {("candidate", 3)}))):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
