"""Inclusive discovery delay floors on synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceMinDelayTest(unittest.TestCase):
    early = dict(source="north", reference="a", occurredAt=1, knownAt=2)
    edge = dict(source="north", reference="b", occurredAt=2, knownAt=5)
    late = dict(source="north", reference="c", occurredAt=3, knownAt=7)
    instant = dict(source="south", reference="a", occurredAt=4, knownAt=4)

    def read(self, bounds, *, fields=None, coverage="complete", **options):
        scope = Scope("team", "lab", "orders")
        rows = (self.early, self.edge, self.late, self.instant)
        grant = dict(original=True, current=True, mapped=True,
                     references={(row["source"], row["reference"]) for row in rows})
        if fields is not None:
            grant["fields"] = fields
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage=coverage, source_min_delay=bounds, **options)

    def test_inclusive_floor_before_limit_leaves_unlisted_source_unfiltered(self):
        self.assertEqual(self.read({"north": 3}, limit=3),
                         dict(status="complete", events=[self.edge, self.late, self.instant], count=3))
        self.assertEqual(self.read({"north": 3, "south": 0}, limit=1),
                         dict(status="truncated", events=[self.edge], count=1))

    def test_intersects_global_and_source_bounds(self):
        self.assertEqual(self.read({"north": 3, "south": 1}, source_max_delay={"north": 3}),
                         dict(status="complete", events=[self.edge], count=1))
        self.assertEqual(self.read({"north": 1, "south": 0}, min_delay=2, max_delay=3),
                         dict(status="complete", events=[self.edge], count=1))

    def test_disjoint_bounds_preserve_coverage_gap(self):
        bounds = {"north": 4, "south": 1}
        self.assertEqual(self.read(bounds, source_max_delay={"north": 3}),
                         dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, max_delay=3, coverage="unknown"),
                         dict(status="partial", reason="gap"))

    def test_requires_source_and_both_times(self):
        fields = {"source", "occurredAt", "knownAt"}
        for missing in fields:
            with self.subTest(missing=missing):
                self.assertEqual(self.read({"north": 0}, fields=fields - {missing}),
                                 dict(status="restricted"))

    def test_rejects_invalid_bounds_even_for_absent_sources(self):
        for bounds in ({}, [], {" ": 1}, {1: 2}, {"x": -1}, {"x": False},
                       {"x": 1.0}, {"north": 3, "x": "1"}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "source_min_delay"):
                self.read(bounds)
