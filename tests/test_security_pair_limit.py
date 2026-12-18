"""Pair limits on sorted synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairLimitTest(unittest.TestCase):
    first = {"source": "edge", "reference": "x", "occurredAt": 1, "knownAt": 5}
    repeat = dict(first, occurredAt=2)
    other = dict(first, reference="y", occurredAt=3)
    extra = dict(first, reference="z", occurredAt=4)
    shared = dict(first, source="relay", occurredAt=5)

    def read(self, *origins, fields=None, **options):
        scope = Scope("west", "test", "ledger")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("edge", "x"), ("edge", "y"), ("edge", "z"), ("relay", "x")}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 6, 6,
                                     coverage="complete", **options)

    def test_sorted_pairs_keep_same_reference_from_other_source(self):
        rows = self.repeat, self.shared, self.first
        self.assertEqual(self.read(*rows, per_pair_limit=1),
                         {"status": "truncated", "events": [self.first, self.shared], "count": 2})
        self.assertEqual(self.read(*rows, per_pair_limit=1, latest_first=True)["events"],
                         [self.shared, self.repeat])
        self.assertEqual(self.read(*rows, per_pair_limit=2),
                         {"status": "complete", "events": [self.first, self.repeat, self.shared],
                          "count": 3})

    def test_pair_cap_precedes_source_and_overall_caps(self):
        rows = self.first, self.repeat, self.other, self.extra, self.shared
        self.assertEqual(self.read(*rows, per_pair_limit=1, per_source_limit=2, limit=3),
                         {"status": "truncated", "events": [self.first, self.other, self.shared],
                          "count": 3})
        self.assertEqual(self.read(*rows, per_pair_limit=1, per_source_limit=2, limit=2)["events"],
                         [self.first, self.other])

    def test_both_fields_required(self):
        for fields in ({"source"}, {"reference"}, {"knownAt"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.read(fields=fields, per_pair_limit=1), {"status": "restricted"})
        self.assertEqual(self.read(self.first, fields={"source", "reference"}, per_pair_limit=1),
                         {"status": "complete", "events": [{"source": "edge", "reference": "x"}],
                          "count": 1})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(per_pair_limit=value)
