"""Bound synthetic events per source, reference and collection delay."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairDelayTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("east", "test", "archive")
        rows = (("x", "a", 1, 3), ("x", "a", 2, 4), ("x", "a", 2, 5),
                ("x", "a", 3, 6), ("x", "b", 4, 6), ("y", "a", 5, 7))
        self.events = [{"scope": self.scope, "origin": {
            "source": source, "reference": ref, "occurredAt": occurred, "knownAt": known}}
            for source, ref, occurred, known in rows]
        self.grant = {"original": True, "current": True, "mapped": True,
                      "references": {("x", "a"), ("x", "b"), ("y", "a")}}

    def read(self, **options):
        return query_security_events(self.events, {self.scope: self.grant}, self.scope,
                                     0, 10, 20, coverage="complete", **options)

    def test_sorted_groups_separate_source_reference_and_delay(self):
        result = self.read(per_pair_delay_limit=1, latest_first=True)
        self.assertEqual(result, {"status": "truncated", "count": 4,
                                  "events": [self.events[i]["origin"] for i in (5, 4, 3, 1)]})
        self.assertEqual(self.read(per_pair_delay_limit=2), self.read())

    def test_after_pair_occurrence_before_overall_limit(self):
        result = self.read(per_pair_occurrence_limit=1, per_pair_delay_limit=1, limit=2)
        self.assertEqual(result["events"], [self.events[i]["origin"] for i in (0, 3)])

    def test_requires_both_identifiers_and_timestamps(self):
        fields = {"source", "reference", "occurredAt", "knownAt"}
        for missing in fields:
            with self.subTest(missing=missing):
                self.grant["fields"] = fields - {missing}
                self.assertEqual(self.read(per_pair_delay_limit=1), {"status": "restricted"})

    def test_empty_and_partial(self):
        self.assertEqual(self.read(per_pair_delay_limit=1, min_delay=4),
                         {"status": "complete", "events": [], "count": 0})
        del self.events[-1]["origin"]["knownAt"]
        self.assertEqual(self.read(per_pair_delay_limit=1, limit=1),
                         {"status": "partial", "reason": "invalid_origin"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "per_pair_delay_limit"):
                self.read(per_pair_delay_limit=value)
