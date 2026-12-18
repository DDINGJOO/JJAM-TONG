"""Pair-specific discovery delay bounds on synthetic events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairMaxDelayTest(unittest.TestCase):
    late = dict(source="north", reference="a", occurredAt=1, knownAt=5)
    edge = dict(source="north", reference="b", occurredAt=2, knownAt=6)
    other = dict(source="east", reference="a", occurredAt=3, knownAt=8)
    instant = dict(source="east", reference="b", occurredAt=4, knownAt=4)

    def read(self, bounds, *, fields=None, coverage="complete", **options):
        scope = Scope("team", "lab", "orders")
        rows = (self.late, self.edge, self.other, self.instant)
        grant = dict(original=True, current=True, mapped=True,
                     references={(row["source"], row["reference"]) for row in rows})
        if fields is not None:
            grant["fields"] = fields
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage=coverage, pair_max_delay=bounds, **options)

    def test_exact_pairs_inclusive_before_limits(self):
        bounds = {("north", "a"): 3, ("north", "b"): 4, ("east", "b"): 0}
        self.assertEqual(self.read(bounds, limit=3),
                         dict(status="complete", events=[self.edge, self.other, self.instant], count=3))
        self.assertEqual(self.read(bounds, per_source_limit=1),
                         dict(status="truncated", events=[self.edge, self.other], count=2))

    def test_intersection_and_missing_coverage(self):
        bounds = {("north", "a"): 3, ("north", "b"): 6, ("east", "a"): 7}
        options = dict(min_delay=1, max_delay=4, source_max_delay={"north": 3})
        self.assertEqual(self.read(bounds, **options), dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, coverage="unknown", **options),
                         dict(status="partial", reason="gap"))

    def test_requires_both_identifiers_and_times(self):
        for missing in self.late:
            with self.subTest(missing=missing):
                self.assertEqual(self.read({("north", "a"): 0}, fields=set(self.late) - {missing}),
                                 dict(status="restricted"))

    def test_rejects_invalid_bounds_even_for_absent_pairs(self):
        pair = ("west", "c")
        for bounds in ({}, [], {"ab": 1}, {("a",): 1}, {(" ", "a"): 1}, {("x", ""): 1},
                       {(1, "a"): 1}, {pair: -1}, {pair: False}, {pair: 1.0},
                       {("north", "b"): 2, pair: "1"}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                self.read(bounds)
