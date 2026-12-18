"""Synthetic source cutovers within a shared occurrence window."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceOccurredFromTest(unittest.TestCase):
    early = dict(source="edge", reference="a", occurredAt=2, knownAt=9)
    boundary = dict(source="edge", reference="b", occurredAt=4, knownAt=6)
    other = dict(source="audit", reference="a", occurredAt=3, knownAt=8)

    def read(self, bounds, *, rows=None, fields=None, coverage="complete", revoke=False, **options):
        scope = Scope("org", "lab", "ledger")
        grants = {("edge", "a"), ("edge", "b"), ("audit", "a")}
        if revoke:
            grants.remove(("edge", "a"))
        grant = dict(original=True, current=True, mapped=True, references=grants)
        if fields is not None:
            grant["fields"] = fields
        if rows is None:
            rows = (self.early, self.boundary, self.other, dict(self.other, occurredAt=1),
                    dict(self.boundary, occurredAt=6), dict(self.boundary, knownAt=11))
        events = [dict(scope=scope, origin=row) for row in rows]
        return query_security_events(events, {scope: grant}, scope, 2, 6, 10,
                                     coverage=coverage, source_occurred_from=bounds, **options)

    def test_inclusive_cutovers_intersect_common_window_before_limit(self):
        self.assertEqual(self.read({"edge": 4}, limit=2),
                         dict(status="complete", events=[self.other, self.boundary], count=2))
        self.assertEqual(self.read({"edge": 0, "audit": 4}, fields={"source", "occurredAt"}),
                         dict(status="complete", count=2, events=[
                             dict(source="edge", occurredAt=2), dict(source="edge", occurredAt=4)]))

    def test_empty_intersection_preserves_gaps_and_invalid_origins(self):
        bounds = {"edge": 6, "audit": 5}
        self.assertEqual(self.read(bounds), dict(status="complete", events=[], count=0))
        self.assertEqual(self.read(bounds, coverage="unknown"), dict(status="partial", reason="gap"))
        for key in ("source", "occurredAt"):
            row = self.early.copy()
            del row[key]
            with self.subTest(key=key):
                self.assertEqual(self.read(bounds, rows=[row]),
                                 dict(status="partial", reason="invalid_origin"))
                self.assertEqual(self.read(bounds, fields={"source", "occurredAt"} - {key}),
                                 dict(status="restricted"))

    def test_cutover_cannot_hide_revocation_or_ambiguity(self):
        self.assertEqual(self.read({"edge": 4}, revoke=True), dict(status="restricted"))
        self.assertEqual(self.read({"edge": 4}, reference="a"),
                         dict(status="partial", reason="ambiguous_source"))

    def test_invalid_bounds_even_for_absent_sources(self):
        for bounds in ({}, [], {" ": 3}, {1: 3}, {"x": True}, {"x": 3.0}, {"edge": 4, "x": "3"}):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "source_occurred_from"):
                self.read(bounds)
