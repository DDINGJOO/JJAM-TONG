"""Exact occurrence timestamps for synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairOccurredTimesTest(unittest.TestCase):
    pair = ("river", "x")
    rows = (
        dict(source="river", reference="x", occurredAt=1, knownAt=5),
        dict(source="river", reference="x", occurredAt=2, knownAt=5),
        dict(source="river", reference="x", occurredAt=3, knownAt=6),
        dict(source="river", reference="x", occurredAt=3, knownAt=8),
        dict(source="river", reference="y", occurredAt=4, knownAt=8),
        dict(source="lake", reference="x", occurredAt=5, knownAt=9),
    )
    times = {pair: {1, 3}, ("lake", "x"): frozenset({2})}

    def read(self, times, *, fields=None, **options):
        scope = Scope("team", "lab", "ledger")
        grant = dict(original=True, current=True, mapped=True,
                     references={self.pair, ("river", "y"), ("lake", "x")})
        if fields is not None:
            grant["fields"] = fields
        events = [dict(scope=scope, origin=row) for row in self.rows]
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage="complete", pair_occurred_times=times, **options)

    def test_exact_occurrences_keep_distinct_known_times_and_unlisted_pairs(self):
        first, _, early, late, other, _ = self.rows
        self.assertEqual(self.read(self.times, per_pair_limit=3, limit=4),
                         dict(status="complete", count=4, events=[first, early, late, other]))
        self.assertEqual(self.read(self.times, limit=2),
                         dict(status="truncated", count=2, events=[first, early]))

    def test_intersection_and_empty_result(self):
        options = dict(source_occurred_from={"river": 2}, source_occurred_until={"river": 4},
                       pair_known_times={self.pair: {5, 8}})
        self.assertEqual(self.read(self.times, **options)["events"], [self.rows[3]])
        self.assertEqual(self.read(self.times, pair_occurred_until={self.pair: 3}, **options),
                         dict(status="complete", count=0, events=[]))

    def test_requires_pair_and_occurrence_access_only(self):
        fields = {"source", "reference", "occurredAt"}
        for field in fields:
            with self.subTest(field=field):
                self.assertEqual(self.read(self.times, fields=fields - {field}),
                                 dict(status="restricted"))
        self.assertEqual(self.read(self.times, fields=fields, limit=1)["events"],
                         [dict(source="river", reference="x", occurredAt=1)])
        self.assertEqual(self.read(self.times, deduplicate=True),
                         dict(status="partial", reason="replica_conflict"))

    def test_invalid_selections_even_for_absent_pairs(self):
        for times in ({}, [], {"xy": {1}}, {("x",): {1}}, {(" ", "x"): {1}}, {("x", ""): {1}},
                      {(1, "x"): {1}}, {self.pair: set()}, {self.pair: [2]}, {self.pair: 2},
                      {self.pair: {False}}, {self.pair: {1.5}}, {("hill", "z"): {"2"}}):
            with self.subTest(times=times), self.assertRaisesRegex(ValueError, "pair_occurred_times"):
                self.read(times)
