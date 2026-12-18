"""Exclusive occurrence cutoffs for synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairUntilTest(unittest.TestCase):
    edge = dict(source="east", reference="a", occurredAt=2, knownAt=7)
    before = dict(source="east", reference="b", occurredAt=3, knownAt=8)
    other = dict(source="west", reference="a", occurredAt=4, knownAt=9)
    bounds = {("east", "a"): 2, ("east", "b"): 4}

    def read(self, bounds, *, fields=None, **options):
        scope = Scope("team", "lab", "catalog")
        grant = dict(original=True, current=True, mapped=True,
                     references={("east", "a"), ("east", "b"), ("west", "a")})
        if fields is not None:
            grant["fields"] = fields
        events = (dict(scope=scope, origin=row) for row in (self.edge, self.before, self.other))
        return query_security_events(events, {scope: grant}, scope, 1, 5, 10,
                                     coverage="complete", pair_occurred_until=bounds, **options)

    def test_exclusive_per_reference_and_unlisted_source_before_limit(self):
        self.assertEqual(self.read(self.bounds, limit=2),
                         dict(status="complete", events=[self.before, self.other], count=2))

    def test_intersection_can_be_empty(self):
        bounds = {**self.bounds, ("west", "a"): 11}
        self.assertEqual(self.read(bounds, source_occurred_until={"west": 4},
                                   pair_occurred_from={("east", "b"): 4}),
                         dict(status="complete", events=[], count=0))

    def test_requires_visible_pair_and_occurrence(self):
        fields = {"source", "reference", "knownAt", "occurredAt"}
        for field in ("source", "reference", "occurredAt"):
            with self.subTest(field=field):
                self.assertEqual(self.read(self.bounds, fields=fields - {field}),
                                 dict(status="restricted"))

    def test_invalid_bounds_even_for_unlisted_pairs(self):
        for bounds in ({}, [], {"ab": 5}, {("x",): 5}, {(" ", "y"): 5}, {("x", 1): 5},
                       {("x", "y"): True}, {("x", "y"): 5.0}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "pair_occurred_until"):
                self.read(bounds)
