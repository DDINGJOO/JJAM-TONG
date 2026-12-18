"""Bound synthetic events by source, reference and occurrence second."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairOccurrenceLimitTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("north", "test", "stock")
        rows = (("x", "a", 1, 6), ("x", "a", 1, 5), ("x", "b", 1, 7),
                ("y", "a", 1, 8), ("x", "a", 2, 9))
        self.events = [{"scope": self.scope, "origin": {
            "source": source, "reference": ref, "occurredAt": occurred, "knownAt": known}}
            for source, ref, occurred, known in rows]
        self.grant = {"original": True, "current": True, "mapped": True,
                      "references": {(source, ref) for source, ref, _, _ in rows}}

    def read(self, coverage="complete", **options):
        return query_security_events(self.events, {self.scope: self.grant}, self.scope,
                                     0, 10, 10, coverage=coverage, **options)

    def test_sorted_copies_keep_other_sources_references_and_occurrences(self):
        for reverse, expected in ((False, [5, 7, 8, 9]), (True, [9, 8, 7, 6])):
            with self.subTest(reverse=reverse):
                result = self.read(per_pair_occurrence_limit=1, order_by="knownAt",
                                   latest_first=reverse)
                self.assertEqual(result["status"], "truncated")
                self.assertEqual(result["count"], 4)
                self.assertEqual([row["knownAt"] for row in result["events"]], expected)
        self.assertEqual(self.read(per_pair_occurrence_limit=2), self.read())

    def test_after_source_occurrence_limit_and_before_overall_limit(self):
        result = self.read(order_by="knownAt", per_source_occurrence_limit=2,
                           per_pair_occurrence_limit=1, limit=2)
        self.assertEqual([row["knownAt"] for row in result["events"]], [5, 8])

    def test_requires_only_grouping_fields(self):
        fields = {"source", "reference", "occurredAt"}
        for missing in fields:
            with self.subTest(missing=missing):
                self.grant["fields"] = fields - {missing}
                self.assertEqual(self.read(per_pair_occurrence_limit=1), {"status": "restricted"})
        self.grant["fields"] = fields
        self.assertEqual(self.read(per_pair_occurrence_limit=1, limit=1),
                         {"status": "truncated", "count": 1,
                          "events": [{"source": "x", "reference": "a", "occurredAt": 1}]})

    def test_empty_partial_and_restricted_results(self):
        self.assertEqual(self.read(per_pair_occurrence_limit=1, known_since=9),
                         {"status": "complete", "events": [], "count": 0})
        self.assertEqual(self.read(per_pair_occurrence_limit=1, coverage="timeout"),
                         {"status": "partial", "reason": "timeout"})
        self.assertEqual(self.read(per_pair_occurrence_limit=1, deduplicate=True),
                         {"status": "partial", "reason": "replica_conflict"})
        self.grant["references"].remove(("y", "a"))
        self.assertEqual(self.read(per_pair_occurrence_limit=1, limit=1), {"status": "restricted"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "per_pair_occurrence_limit"):
                self.read(per_pair_occurrence_limit=value)
