"""Minimum discovery delays for synthetic source and reference pairs."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairMinDelayTest(unittest.TestCase):
    early = dict(source="lake", reference="x", occurredAt=1, knownAt=3)
    edge = dict(source="lake", reference="x", occurredAt=2, knownAt=5)
    sibling = dict(source="lake", reference="y", occurredAt=3, knownAt=4)
    instant = dict(source="hill", reference="x", occurredAt=4, knownAt=4)

    def read(self, bounds, *, fields=None, coverage="complete", **options):
        scope = Scope("team", "lab", "audit")
        rows = (self.early, self.edge, self.sibling, self.instant)
        grant = dict(original=True, current=True, mapped=True,
                     references={(row["source"], row["reference"]) for row in rows})
        if fields is not None:
            grant["fields"] = fields
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage=coverage, pair_min_delay=bounds, **options)

    def test_exact_pair_threshold_before_pair_and_total_limits(self):
        bounds = {("lake", "x"): 3}
        self.assertEqual(self.read(bounds, pair_limits={("lake", "x"): 1}, limit=3),
                         dict(status="complete", events=[self.edge, self.sibling, self.instant], count=3))
        self.assertEqual(self.read({**bounds, ("hill", "x"): 0})["events"],
                         [self.edge, self.sibling, self.instant])
        self.assertEqual(self.read(bounds, limit=1),
                         dict(status="truncated", events=[self.edge], count=1))

    def test_intersects_global_source_and_pair_bounds(self):
        bounds = {("lake", "x"): 3, ("hill", "x"): 0}
        options = dict(min_delay=1, source_min_delay={"lake": 2})
        self.assertEqual(self.read(bounds, pair_max_delay={("lake", "x"): 3}, **options),
                         dict(status="complete", events=[self.edge], count=1))
        self.assertEqual(self.read(bounds, pair_max_delay={("lake", "x"): 2}, **options),
                         dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, coverage="unknown", **options),
                         dict(status="partial", reason="gap"))

    def test_requires_all_four_fields(self):
        for missing in self.edge:
            with self.subTest(missing=missing):
                self.assertEqual(self.read({("lake", "x"): 3}, fields=set(self.edge) - {missing}),
                                 dict(status="restricted"))

    def test_rejects_invalid_bounds_including_unlisted_pairs(self):
        pair = ("ridge", "z")
        for bounds in ({}, [], {"xy": 1}, {("x",): 1}, {(" ", "x"): 1}, {("x", ""): 1},
                       {(1, "x"): 1}, {pair: -1}, {pair: False}, {pair: 1.5},
                       {("lake", "x"): 3, pair: "2"}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "pair_min_delay"):
                self.read(bounds)
