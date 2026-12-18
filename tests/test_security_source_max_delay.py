"""Per-source discovery delay bounds on synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceMaxDelayTest(unittest.TestCase):
    late = dict(source="north", reference="a", occurredAt=1, knownAt=5)
    edge = dict(source="north", reference="b", occurredAt=2, knownAt=5)
    other = dict(source="east", reference="a", occurredAt=3, knownAt=7)
    instant = dict(source="west", reference="c", occurredAt=4, knownAt=4)

    def read(self, bounds, *, fields=None, coverage="complete", **options):
        scope = Scope("team", "lab", "orders")
        rows = (self.late, self.edge, self.other, self.instant)
        grant = dict(original=True, current=True, mapped=True,
                     references={(row["source"], row["reference"]) for row in rows})
        if fields is not None:
            grant["fields"] = fields
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage=coverage, source_max_delay=bounds, **options)

    def test_inclusive_bounds_and_unlisted_source_before_limit(self):
        self.assertEqual(self.read({"north": 3, "west": 0}, limit=3),
                         dict(status="complete", events=[self.edge, self.other, self.instant], count=3))
        self.assertEqual(self.read({"north": 3, "east": 5}, min_delay=3, max_delay=3),
                         dict(status="complete", events=[self.edge], count=1))

    def test_empty_intersection_preserves_coverage_gap(self):
        bounds = {"north": 2, "east": 1}
        self.assertEqual(self.read(bounds, min_delay=3),
                         dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, min_delay=3, coverage="unknown"),
                         dict(status="partial", reason="gap"))

    def test_requires_source_and_both_times(self):
        fields = {"source", "occurredAt", "knownAt"}
        for missing in fields:
            with self.subTest(missing=missing):
                self.assertEqual(self.read({"north": 0}, fields=fields - {missing}),
                                 dict(status="restricted"))

    def test_rejects_invalid_mappings_even_for_absent_sources(self):
        for bounds in ({}, [], {" ": 1}, {1: 2}, {"x": -1}, {"x": False},
                       {"x": 1.0}, {"north": 3, "x": "1"}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                self.read(bounds)
