"""Bound synthetic events by source, reference and knowledge timestamp."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairKnownLimitTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("north", "test", "stock")
        rows = (("x", "a", 2, 8), ("x", "a", 1, 8), ("x", "b", 3, 8),
                ("y", "a", 4, 8), ("x", "a", 5, 9))
        self.events = [{"scope": self.scope, "origin": {
            "source": source, "reference": ref, "occurredAt": occurred, "knownAt": known}}
            for source, ref, occurred, known in rows]
        self.grant = {"original": True, "current": True, "mapped": True,
                      "references": {(source, ref) for source, ref, _, _ in rows}}

    def read(self, coverage="complete", **options):
        return query_security_events(self.events, {self.scope: self.grant}, self.scope,
                                     0, 10, 10, coverage=coverage, **options)

    def test_sorted_triples_keep_other_sources_references_and_later_arrivals(self):
        for reverse, expected in ((False, [1, 3, 4, 5]), (True, [5, 4, 3, 2])):
            with self.subTest(reverse=reverse):
                result = self.read(per_pair_known_limit=1, latest_first=reverse)
                self.assertEqual(result["status"], "truncated")
                self.assertEqual(result["count"], 4)
                self.assertEqual([row["occurredAt"] for row in result["events"]], expected)
        self.assertEqual(self.read(per_pair_known_limit=2), self.read())

    def test_after_existing_group_limits_and_before_overall_limit(self):
        result = self.read(per_source_known_limit=2, per_pair_known_limit=1, limit=2)
        self.assertEqual([row["occurredAt"] for row in result["events"]], [1, 4])

    def test_requires_only_grouping_fields(self):
        fields = {"source", "reference", "knownAt"}
        for missing in fields:
            with self.subTest(missing=missing):
                self.grant["fields"] = fields - {missing}
                self.assertEqual(self.read(per_pair_known_limit=1), {"status": "restricted"})
        self.grant["fields"] = fields
        self.assertEqual(self.read(per_pair_known_limit=1, limit=1),
                         {"status": "truncated", "count": 1,
                          "events": [{"source": "x", "reference": "a", "knownAt": 8}]})

    def test_empty_partial_and_restricted_results(self):
        self.assertEqual(self.read(per_pair_known_limit=1, known_since=9),
                         {"status": "complete", "events": [], "count": 0})
        self.assertEqual(self.read(per_pair_known_limit=1, coverage="timeout"),
                         {"status": "partial", "reason": "timeout"})
        self.assertEqual(self.read(per_pair_known_limit=1, deduplicate=True),
                         {"status": "partial", "reason": "replica_conflict"})
        self.grant["references"].remove(("y", "a"))
        self.assertEqual(self.read(per_pair_known_limit=1, limit=1), {"status": "restricted"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "per_pair_known_limit"):
                self.read(per_pair_known_limit=value)
