"""Synthetic event handover with per-source occurrence cutoffs."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceOccurredUntilTest(unittest.TestCase):
    boundary = dict(source="west", reference="a", occurredAt=3, knownAt=9)
    late = dict(source="west", reference="b", occurredAt=4, knownAt=5)
    successor = dict(source="east", reference="b", occurredAt=5, knownAt=7)

    def read(self, bounds, *, rows=None, fields=None, coverage="complete", revoke=False, **options):
        scope = Scope("org", "lab", "ledger")
        refs = {("west", "a"), ("west", "b"), ("east", "b")}
        if revoke:
            refs.remove(("west", "b"))
        grant = dict(original=True, current=True, mapped=True, references=refs)
        if fields is not None:
            grant["fields"] = fields
        if rows is None:
            rows = (self.boundary, self.late, self.successor, dict(self.boundary, occurredAt=1),
                    dict(self.boundary, occurredAt=6), dict(self.boundary, knownAt=11))
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 2, 6, 10,
                                     coverage=coverage, source_occurred_until=bounds, **options)

    def test_exclusive_cutoff_before_limit_preserves_unlisted_successor(self):
        self.assertEqual(self.read({"west": 4}, limit=2),
                         dict(status="complete", events=[self.boundary, self.successor], count=2))
        self.assertEqual(self.read({"west": 8, "east": 4}, source_occurred_from={"west": 4}),
                         dict(status="complete", events=[self.late], count=1))

    def test_empty_intersection_preserves_coverage_gap(self):
        options = dict(source_occurred_from={"west": 4})
        bounds = {"west": 4, "east": 1}
        self.assertEqual(self.read(bounds, **options), dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, coverage="unknown", **options), dict(status="partial", reason="gap"))

    def test_cutoff_preserves_access_and_origin_checks(self):
        bounds = {"west": 4}
        self.assertEqual(self.read(bounds, revoke=True), dict(status="restricted"))
        self.assertEqual(self.read(bounds, reference="b"), dict(status="partial", reason="ambiguous_source"))
        for key in ("source", "occurredAt"):
            row = self.late.copy()
            del row[key]
            self.assertEqual(self.read(bounds, rows=[row]), dict(status="partial", reason="invalid_origin"))
            self.assertEqual(self.read(bounds, fields={"source", "occurredAt"} - {key}),
                             dict(status="restricted"))

    def test_invalid_bounds_even_for_absent_sources(self):
        for bounds in ({}, [], {" ": 3}, {1: 3}, {"x": True}, {"x": 3.0}, {"west": 4, "x": "3"}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "source_occurred_until"):
                self.read(bounds)
