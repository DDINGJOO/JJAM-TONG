"""Individual source limits on sorted synthetic events."""

import unittest
from types import MappingProxyType

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceLimitsTest(unittest.TestCase):
    rows = [{"source": name, "reference": str(i), "occurredAt": i, "knownAt": 9}
            for i, name in enumerate(("edge", "edge", "log", "log", "log", "db", "db", "db"))]

    def read(self, *rows, fields=None, **options):
        scope = Scope("west", "test", "archive")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {(row["source"], row["reference"]) for row in self.rows}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": row} for row in rows)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage="complete", **options)

    def test_sorted_caps_precede_global_limit_and_preserve_unlisted_rows(self):
        limits = MappingProxyType({"edge": 1, "log": 2})
        result = self.read(*reversed(self.rows), source_limits=limits, limit=4)
        self.assertEqual(result, {"status": "truncated", "count": 4,
                                  "events": [self.rows[i] for i in (0, 2, 3, 5)]})
        self.assertEqual(self.read(*self.rows, latest_first=True, source_limits=limits)["events"],
                         [self.rows[i] for i in (7, 6, 5, 4, 3, 1)])

    def test_smaller_cap_applies_and_exact_fit_is_complete(self):
        result = self.read(*self.rows, source_limits={"edge": 1, "log": 3}, per_source_limit=2)
        self.assertEqual(result, {"status": "truncated", "count": 5,
                                  "events": [self.rows[i] for i in (0, 2, 3, 5, 6)]})
        self.assertEqual(self.read(*self.rows, source_limits={"edge": 2}),
                         {"status": "complete", "count": 8, "events": self.rows})

    def test_permissions_apply_even_to_rows_beyond_the_cap(self):
        self.assertEqual(self.read(fields={"reference"}, source_limits={"edge": 1}),
                         {"status": "restricted"})
        hidden = dict(self.rows[1], reference="ungranted")
        self.assertEqual(self.read(self.rows[0], hidden, source_limits={"edge": 1}),
                         {"status": "restricted"})

    def test_empty_window_still_requires_selected_source_coverage(self):
        options = {"list_sources": {"edge", "db"}, "source_limits": {"edge": 1}}
        coverage = {"edge": "complete"}
        self.assertEqual(self.read(source_coverage=coverage, **options),
                         {"status": "partial", "reason": "gap"})
        self.assertEqual(self.read(source_coverage=dict(coverage, db="complete"), **options),
                         {"status": "complete", "events": [], "count": 0})

    def test_invalid_source_limits(self):
        for limits in ({}, [], 1, {" ": 1}, {2: 1}, {"db": 0}, {"db": -1},
                       {"db": True}, {"db": 1.5}, {"db": "2"}, {"edge": 1, "db": None}):
            with self.subTest(limits=limits), self.assertRaisesRegex(ValueError, "source_limits"):
                self.read(source_limits=limits)
