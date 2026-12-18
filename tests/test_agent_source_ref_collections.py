"""Select exact reference and collection tick pairs per source for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceRefCollectionsTest(unittest.TestCase):
    scope = Scope("garden", "lab", "valve", "b3", 2)
    pairs = {"flow": {("a", 1), ("b", 4)}, "level": frozenset({("a", 4)})}

    def rows(self):
        return [dict(scope=self.scope, source=source, originalRef=ref, version="v1",
                     collectedAt=tick)
                for source in self.pairs for ref in ("a", "b") for tick in (4, 1)]

    def read(self, rows, pairs, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=dict.fromkeys(self.pairs, "complete"),
                                   source_ref_collections=pairs, **options)

    def test_cross_pairs_are_skipped_before_order_and_limits(self):
        groups = self.read(self.rows(), self.pairs, newest_first=True,
                           source_limits={"flow": 1, "level": 1})["sources"]
        for source, ref, status in (("flow", "b", "truncated"), ("level", "a", "complete")):
            self.assertEqual(groups[source]["status"], status)
            self.assertEqual([(r["originalRef"], r["collectedAt"])
                              for r in groups[source]["records"]], [(ref, 4)])

    def test_existing_filters_intersect_to_empty(self):
        result = self.read(self.rows(), self.pairs, source_refs={"flow": "a", "level": "a"},
                           source_collection_ticks={"flow": {4}, "level": {1}})
        self.assertEqual(result["status"], "no-data")

    def test_missing_fields_and_denied_source(self):
        rows = self.rows()
        rows[0].pop("originalRef")
        rows[1].pop("collectedAt")
        result = self.read(rows, {"flow": {("a", 1)}}, source_grants={"flow": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["flow"])
        flow = result["sources"]["flow"]
        self.assertEqual(flow["status"], "partial")
        self.assertEqual(flow["records"], [])
        self.assertCountEqual(flow["gaps"], ["missing-origin", "freshness-unknown"])

    def test_invalid_pairs_fail_before_scan(self):
        invalid = [{("a", 1)}, {"flow": {("a", 1)}}]
        invalid.extend(dict(self.pairs, level=value) for value in
                       (set(), [("a", 4)], {("a",)}, {(" ", 1)}, {("a", True)}, {("a", 4.0)}))
        for pairs in invalid:
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
