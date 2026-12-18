"""Exact discovery delays for synthetic event pairs."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairDelaysTest(unittest.TestCase):
    pair = ("lake", "x")
    rows = (
        dict(source="lake", reference="x", occurredAt=1, knownAt=3),
        dict(source="lake", reference="x", occurredAt=2, knownAt=2),
        dict(source="lake", reference="x", occurredAt=3, knownAt=7),
        dict(source="lake", reference="y", occurredAt=4, knownAt=6),
        dict(source="hill", reference="x", occurredAt=5, knownAt=9),
    )

    def read(self, delays, *, rows=None, coverage="complete", **options):
        scope = Scope("team", "lab", "audit")
        grant = dict(original=True, current=True, mapped=True,
                     references={self.pair, ("lake", "y"), ("hill", "x")})
        if "fields" in options:
            grant["fields"] = options.pop("fields")
        events = [dict(scope=scope, origin=row) for row in (self.rows if rows is None else rows)]
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage=coverage, pair_delays=delays, **options)

    def test_distinct_delays_per_pair_before_limits(self):
        delays = {self.pair: {0, 4}, ("hill", "x"): frozenset({2})}
        self.assertEqual(self.read(delays, per_pair_limit=2, limit=3),
                         dict(status="complete", count=3, events=list(self.rows[1:4])))
        self.assertEqual(self.read(delays, limit=1),
                         dict(status="truncated", count=1, events=[self.rows[1]]))

    def test_intersects_existing_bounds(self):
        delays = {self.pair: {0, 4}}
        options = dict(min_delay=1, source_max_delay={"hill": 3},
                       pair_min_delay={("lake", "y"): 3})
        self.assertEqual(self.read(delays, **options)["events"], [self.rows[2]])
        self.assertEqual(self.read(delays, pair_max_delay={self.pair: 3}, **options),
                         dict(status="complete", count=0, events=[]))

    def test_filter_cannot_hide_missing_data_or_conflicts(self):
        delays = {self.pair: {0}}
        self.assertEqual(self.read(delays, coverage="unknown"), dict(status="partial", reason="gap"))
        self.assertEqual(self.read(delays, rows=[dict(self.rows[0], knownAt=None)]),
                         dict(status="partial", reason="invalid_origin"))
        self.assertEqual(self.read(delays, deduplicate=True),
                         dict(status="partial", reason="replica_conflict"))

    def test_requires_fields_and_event_grant_even_for_excluded_rows(self):
        for missing in self.rows[0]:
            with self.subTest(missing=missing):
                self.assertEqual(self.read({self.pair: {8}}, fields=set(self.rows[0]) - {missing}),
                                 dict(status="restricted"))
        self.assertEqual(self.read({("ridge", "x"): {8}}, rows=[dict(self.rows[0], source="ridge")]),
                         dict(status="restricted"))

    def test_rejects_invalid_mappings_even_for_absent_pairs(self):
        for delays in ({}, [], {"xy": {1}}, {("x",): {1}}, {(" ", "x"): {1}}, {("x", ""): {1}},
                       {(1, "x"): {1}}, {self.pair: set()}, {self.pair: [2]}, {self.pair: 2},
                       {self.pair: {False}}, {self.pair: {1.5}}, {self.pair: {"2"}},
                       {self.pair: {0}, ("ridge", "z"): {1, -1}}):
            with self.subTest(delays=delays), self.assertRaisesRegex(ValueError, "pair_delays"):
                self.read(delays)
