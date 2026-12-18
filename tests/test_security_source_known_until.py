"""Inclusive per-source knowledge cutoffs on synthetic events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceKnownUntilTest(unittest.TestCase):
    late = dict(source="north", reference="a", occurredAt=1, knownAt=9)
    edge = dict(source="north", reference="b", occurredAt=2, knownAt=7)
    other = dict(source="south", reference="a", occurredAt=3, knownAt=10)

    def read(self, bounds, *, rows=None, fields=None, coverage="complete", revoke=False, **options):
        scope = Scope("unit", "test", "audit")
        refs = {("north", "a"), ("north", "b"), ("south", "a")}
        if revoke:
            refs.remove(("north", "a"))
        grant = dict(original=True, current=True, mapped=True, references=refs)
        if fields is not None:
            grant["fields"] = fields
        if rows is None:
            rows = (self.late, self.edge, self.other, dict(self.other, knownAt=11))
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 1, 5, 10,
                                     coverage=coverage, source_known_until=bounds, **options)

    def test_inclusive_cutoff_before_limits_keeps_unlisted_sources(self):
        self.assertEqual(self.read({"north": 7}, limit=2, per_source_limit=1),
                         dict(status="complete", events=[self.edge, self.other], count=2))
        self.assertEqual(self.read({"north": 7, "south": 10}, limit=1),
                         dict(status="truncated", events=[self.edge], count=1))

    def test_intersection_with_common_and_source_floors(self):
        bounds = {"north": 7, "south": 9}
        self.assertEqual(self.read(bounds, source_known_since={"north": 7}, known_since=6),
                         dict(status="complete", events=[self.edge], count=1))
        for options in (dict(known_since=7), dict(source_known_since={"north": 8})):
            self.assertEqual(self.read(bounds, **options), dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, coverage="unknown"), dict(status="partial", reason="gap"))

    def test_cutoff_preserves_access_and_origin_checks(self):
        bounds = {"north": 7}
        self.assertEqual(self.read(bounds, revoke=True), dict(status="restricted"))
        self.assertEqual(self.read(bounds, reference="a"), dict(status="partial", reason="ambiguous_source"))
        for key in ("source", "knownAt"):
            row = self.late.copy()
            del row[key]
            self.assertEqual(self.read(bounds, rows=[row]), dict(status="partial", reason="invalid_origin"))
            self.assertEqual(self.read(bounds, fields={"source", "knownAt"} - {key}),
                             dict(status="restricted"))

    def test_invalid_cutoffs_even_for_absent_sources(self):
        for bounds in ({}, [], {" ": 7}, {1: 7}, {"x": True}, {"x": 7.0}, {"x": "7"}, {"x": 11}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "source_known_until"):
                self.read(bounds)
