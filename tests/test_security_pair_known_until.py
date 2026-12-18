"""Inclusive knowledge cutoffs for synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairKnownUntilTest(unittest.TestCase):
    late = dict(source="north", reference="a", occurredAt=1, knownAt=7)
    edge = dict(source="north", reference="b", occurredAt=2, knownAt=7)
    other = dict(source="south", reference="a", occurredAt=3, knownAt=8)
    bounds = {("north", "a"): 6, ("north", "b"): 7}

    def read(self, bounds, *, fields=None, coverage="complete", **options):
        scope = Scope("team", "lab", "catalog")
        grant = dict(original=True, current=True, mapped=True,
                     references={("north", "a"), ("north", "b"), ("south", "a")})
        if fields is not None:
            grant["fields"] = fields
        events = (dict(scope=scope, origin=row) for row in (self.late, self.edge, self.other))
        return query_security_events(events, {scope: grant}, scope, 1, 5, 10,
                                     coverage=coverage, pair_known_until=bounds, **options)

    def test_inclusive_exact_pair_and_unlisted_source_before_limit(self):
        self.assertEqual(self.read(self.bounds, limit=2),
                         dict(status="complete", events=[self.edge, self.other], count=2))

    def test_intersection_with_other_windows(self):
        self.assertEqual(self.read(self.bounds, known_since=7),
                         dict(status="complete", events=[self.other], count=1))
        self.assertEqual(self.read(self.bounds, source_known_until={"south": 7},
                                   pair_known_since={("north", "b"): 8}),
                         dict(status="complete", events=[], count=0))

    def test_access_and_incomplete_coverage(self):
        fields = {"source", "reference", "knownAt", "occurredAt"}
        for field in ("source", "reference", "knownAt"):
            with self.subTest(field=field):
                self.assertEqual(self.read(self.bounds, fields=fields - {field}),
                                 dict(status="restricted"))
        self.assertEqual(self.read(self.bounds, coverage="delayed"),
                         dict(status="partial", reason="delayed"))
        self.assertEqual(self.read(self.bounds, reference="a"),
                         dict(status="partial", reason="ambiguous_source"))

    def test_invalid_bounds_even_for_unlisted_pairs(self):
        for bounds in ({}, [], {"ab": 5}, {("x",): 5}, {(" ", "y"): 5}, {("x", 1): 5},
                       {("x", "y"): True}, {("x", "y"): 5.0}, {("x", "y"): 11}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "pair_known_until"):
                self.read(bounds)
