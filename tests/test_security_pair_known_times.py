"""Exact knowledge timestamps for synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairKnownTimesTest(unittest.TestCase):
    pair = ("delta", "a")
    rows = (
        dict(source="delta", reference="a", occurredAt=1, knownAt=4),
        dict(source="delta", reference="a", occurredAt=2, knownAt=6),
        dict(source="delta", reference="a", occurredAt=3, knownAt=10),
        dict(source="delta", reference="b", occurredAt=4, knownAt=6),
        dict(source="peak", reference="a", occurredAt=5, knownAt=10),
    )
    times = {pair: {4, 10}, ("peak", "a"): frozenset({6})}

    def read(self, times, *, rows=None, fields=None, coverage="complete", **options):
        scope = Scope("team", "lab", "catalog")
        grant = dict(original=True, current=True, mapped=True,
                     references={self.pair, ("delta", "b"), ("peak", "a")})
        if fields is not None:
            grant["fields"] = fields
        events = [dict(scope=scope, origin=row) for row in (self.rows if rows is None else rows)]
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage=coverage, pair_known_times=times, **options)

    def test_exact_times_per_pair_before_limits_preserve_unlisted_pair(self):
        first, _, last, other, _ = self.rows
        self.assertEqual(self.read(self.times, per_pair_limit=2, limit=3),
                         dict(status="complete", count=3, events=[first, last, other]))
        self.assertEqual(self.read(self.times, limit=2),
                         dict(status="truncated", count=2, events=[first, last]))

    def test_intersection_with_existing_windows(self):
        options = dict(known_since=4, source_known_since={"delta": 7})
        self.assertEqual(self.read(self.times, **options)["events"], [self.rows[2]])
        self.assertEqual(self.read(self.times, pair_known_until={self.pair: 9}, **options),
                         dict(status="complete", count=0, events=[]))

    def test_access_before_filtering(self):
        fields = {"source", "reference", "knownAt"}
        for field in fields:
            with self.subTest(field=field):
                self.assertEqual(self.read(self.times, fields=fields - {field}),
                                 dict(status="restricted"))
        self.assertEqual(self.read(self.times, fields=fields, limit=1)["events"],
                         [dict(source="delta", reference="a", knownAt=4)])
        self.assertEqual(self.read({("ridge", "a"): {8}}, rows=[dict(self.rows[0], source="ridge")]),
                         dict(status="restricted"))

    def test_preserves_partial_results(self):
        self.assertEqual(self.read(self.times, coverage="unknown"), dict(status="partial", reason="gap"))
        self.assertEqual(self.read(self.times, rows=[dict(self.rows[0], knownAt=None)]),
                         dict(status="partial", reason="invalid_origin"))
        self.assertEqual(self.read(self.times, deduplicate=True),
                         dict(status="partial", reason="replica_conflict"))

    def test_invalid_times_even_for_absent_pairs(self):
        for times in ({}, [], {"xy": {1}}, {("x",): {1}}, {(" ", "x"): {1}}, {("x", ""): {1}},
                      {(1, "x"): {1}}, {self.pair: set()}, {self.pair: [2]}, {self.pair: 2},
                      {self.pair: {False}}, {self.pair: {1.5}}, {self.pair: {"2"}},
                      {self.pair: {4}, ("ridge", "z"): {1, 11}}):
            with self.subTest(times=times), self.assertRaisesRegex(ValueError, "pair_known_times"):
                self.read(times)
