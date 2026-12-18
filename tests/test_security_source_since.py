"""Source-specific knowledge windows for synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceSinceTest(unittest.TestCase):
    early = dict(source="east", reference="a", occurredAt=1, knownAt=6)
    edge = dict(source="east", reference="b", occurredAt=2, knownAt=7)
    other = dict(source="west", reference="a", occurredAt=3, knownAt=6)
    last = dict(source="west", reference="c", occurredAt=4, knownAt=10)

    def read(self, bounds, *, fields=None, coverage="complete", rows=None, revoked=None, **options):
        scope = Scope("team", "lab", "ledger")
        grant = dict(original=True, current=True, mapped=True,
                     references={("east", "a"), ("east", "b"), ("west", "a"), ("west", "c")})
        if revoked is not None:
            grant["references"].remove(revoked)
        if fields is not None:
            grant["fields"] = fields
        if rows is None:
            rows = (self.early, self.edge, self.other, self.last,
                    dict(self.last, knownAt=11), dict(self.last, occurredAt=5))
        events = (dict(scope=scope, origin=row) for row in rows)
        return query_security_events(events, {scope: grant}, scope, 1, 5, 10,
                                     coverage=coverage, source_known_since=bounds, **options)

    def test_inclusive_floor_precedes_limits_and_preserves_unlisted_sources(self):
        self.assertEqual(self.read({"east": 7}, limit=3),
                         dict(status="complete", events=[self.edge, self.other, self.last], count=3))
        self.assertEqual(self.read({"west": 10, "east": 7}, limit=1),
                         dict(status="truncated", events=[self.edge], count=1))

    def test_common_floor_remains_exclusive_and_upper_bound_inclusive(self):
        self.assertEqual(self.read({"east": 6, "west": 10}, known_since=7),
                         dict(status="complete", events=[self.last], count=1))
        self.assertEqual(self.read({"east": 7, "west": 10}, fields={"source", "knownAt"}),
                         dict(status="complete", count=2, events=[
                             dict(source="east", knownAt=7), dict(source="west", knownAt=10)]))

    def test_empty_window_preserves_gaps_and_missing_origin_fields(self):
        bounds = {"east": 8, "west": 7}
        self.assertEqual(self.read(bounds, rows=[self.early, self.other]),
                         dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, coverage="unknown"), dict(status="partial", reason="gap"))
        for key in ("source", "knownAt"):
            row = self.early.copy()
            del row[key]
            with self.subTest(key=key):
                self.assertEqual(self.read(bounds, rows=[row]),
                                 dict(status="partial", reason="invalid_origin"))
                self.assertEqual(self.read(bounds, fields={"source", "knownAt"} - {key}),
                                 dict(status="restricted"))

    def test_floor_cannot_hide_revocation_or_disambiguate_a_reference(self):
        bounds = {"east": 7}
        self.assertEqual(self.read(bounds, reference="a", revoked=("east", "a")),
                         dict(status="restricted"))
        self.assertEqual(self.read(bounds, reference="a"),
                         dict(status="partial", reason="ambiguous_source"))

    def test_floor_cannot_hide_conflicting_replica_timestamps(self):
        copies = [self.early, dict(self.early, knownAt=7)]
        self.assertEqual(self.read({"east": 7}, rows=copies, deduplicate=True),
                         dict(status="partial", reason="replica_conflict"))

    def test_rejects_invalid_bounds_even_for_absent_sources(self):
        for bounds in ({}, [], {" ": 2}, {1: 2}, {"x": True}, {"x": 2.0},
                       {"x": "2"}, {"east": 7, "x": 11}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "source_known_since"):
                self.read(bounds)
