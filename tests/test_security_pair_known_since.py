"""Inclusive knowledge bounds for synthetic source/reference pairs."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairKnownSinceTest(unittest.TestCase):
    early = dict(source="east", reference="a", occurredAt=1, knownAt=6)
    edge = dict(source="east", reference="b", occurredAt=2, knownAt=7)
    other = dict(source="west", reference="a", occurredAt=3, knownAt=6)
    bounds = {("east", "a"): 10, ("east", "b"): 7}

    def read(self, bounds, *, fields=None, rows=None, **options):
        scope = Scope("team", "lab", "ledger")
        grant = dict(original=True, current=True, mapped=True,
                     references={("east", "a"), ("east", "b"), ("west", "a")})
        if fields is not None:
            grant["fields"] = fields
        if rows is None:
            rows = (self.early, self.edge, self.other)
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 1, 5, 10,
                                     coverage="complete", pair_known_since=bounds, **options)

    def test_exact_pairs_include_boundary_and_leave_other_sources_unchanged(self):
        self.assertEqual(self.read(self.bounds, limit=2),
                         dict(status="complete", events=[self.edge, self.other], count=2))
        last = dict(self.early, knownAt=10)
        self.assertEqual(self.read(self.bounds, rows=[last, dict(last, knownAt=11)]),
                         dict(status="complete", events=[last], count=1))

    def test_intersection_with_common_and_source_windows(self):
        empty = dict(status="complete", events=[], count=0)
        self.assertEqual(self.read(self.bounds, known_since=7), empty)
        self.assertEqual(self.read(self.bounds, source_known_since={"east": 8, "west": 7}), empty)
        self.assertEqual(self.read(self.bounds, source_known_until={"east": 6}),
                         dict(status="complete", events=[self.other], count=1))

    def test_missing_permissions_and_incomplete_evidence(self):
        fields = {"source", "reference", "knownAt"}
        for field in fields:
            with self.subTest(field=field):
                self.assertEqual(self.read(self.bounds, fields=fields - {field}), dict(status="restricted"))
        self.assertEqual(self.read(self.bounds, reference="a"),
                         dict(status="partial", reason="ambiguous_source"))
        self.assertEqual(self.read(self.bounds, rows=[self.early, dict(self.early, knownAt=10)],
                                   deduplicate=True), dict(status="partial", reason="replica_conflict"))

    def test_invalid_bounds_even_for_unlisted_pairs(self):
        for bounds in ({}, [], {"ab": 5}, {("x",): 5}, {(" ", "y"): 5}, {("x", 1): 5},
                       {("x", "y"): True}, {("x", "y"): 5.0}, {("x", "y"): 11}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "pair_known_since"):
                self.read(bounds)
