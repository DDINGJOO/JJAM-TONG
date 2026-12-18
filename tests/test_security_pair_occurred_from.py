"""Occurrence windows for synthetic source/reference pairs."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairOccurredFromTest(unittest.TestCase):
    early = dict(source="alpha", reference="r", occurredAt=2, knownAt=7)
    edge = dict(source="alpha", reference="s", occurredAt=2, knownAt=8)
    other = dict(source="beta", reference="r", occurredAt=3, knownAt=7)
    bounds = {("alpha", "r"): 3, ("alpha", "s"): 2}

    def read(self, bounds, *, fields=None, rows=None, **options):
        scope = Scope("ops", "lab", "queue")
        grant = dict(original=True, current=True, mapped=True,
                     references={("alpha", "r"), ("alpha", "s"), ("beta", "r")})
        if fields is not None:
            grant["fields"] = fields
        if rows is None:
            rows = (self.early, self.edge, self.other)
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 2, 6, 9,
                                     coverage="complete", pair_occurred_from=bounds, **options)

    def test_exact_pairs_and_inclusive_boundary_before_limit(self):
        self.assertEqual(self.read(self.bounds, limit=2),
                         dict(status="complete", events=[self.edge, self.other], count=2))
        rows = [dict(self.edge, occurredAt=t) for t in (1, 2, 6)]
        self.assertEqual(self.read({("alpha", "s"): -1}, rows=rows),
                         dict(status="complete", events=[self.edge], count=1))

    def test_intersection_and_empty_results(self):
        empty = dict(status="complete", events=[], count=0)
        self.assertEqual(self.read(self.bounds, source_occurred_from={"alpha": 3},
                                   source_occurred_until={"beta": 3}), empty)
        self.assertEqual(self.read(self.bounds, pair_known_until={("alpha", "s"): 7}),
                         dict(status="complete", events=[self.other], count=1))
        self.assertEqual(self.read({("alpha", "r"): 10}, rows=[self.early]), empty)

    def test_field_access_and_evidence_checks_precede_filtering(self):
        fields = {"source", "reference", "occurredAt"}
        for field in fields:
            with self.subTest(field=field):
                self.assertEqual(self.read(self.bounds, fields=fields - {field}), dict(status="restricted"))
        self.assertEqual(self.read(self.bounds, fields=fields, rows=[self.edge]),
                         dict(status="complete", events=[dict(source="alpha", reference="s", occurredAt=2)],
                              count=1))
        self.assertEqual(self.read(self.bounds, reference="r"),
                         dict(status="partial", reason="ambiguous_source"))
        self.assertEqual(self.read(self.bounds, rows=[self.early, dict(self.early, occurredAt=3)],
                                   deduplicate=True), dict(status="partial", reason="replica_conflict"))

    def test_invalid_bounds_even_without_events(self):
        for bounds in ({}, [], {"ab": 3}, {("x",): 3}, {(" ", "y"): 3}, {("x", 1): 3},
                       {("x", "y"): True}, {("x", "y"): 3.0}, {("x", "y"): None}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "pair_occurred_from"):
                self.read(bounds, rows=[])
