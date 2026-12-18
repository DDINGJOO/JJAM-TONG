"""Minimum delay between synthetic event occurrence and discovery."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityMinDelayTest(unittest.TestCase):
    fast = {"source": "ops", "reference": "a", "occurredAt": 10, "knownAt": 10}
    slow = dict(fast, reference="b", occurredAt=12, knownAt=17)

    def read(self, *origins, fields=None, coverage="complete", **options):
        scope = Scope("east", "lab", "catalog")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("ops", "a"), ("ops", "b"), ("edge", "b")}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 10, 20, 30,
                                     coverage=coverage, **options)

    def test_inclusive_before_limit(self):
        self.assertEqual(self.read(self.fast, self.slow, min_delay=5, limit=1),
                         {"status": "complete", "events": [self.slow], "count": 1})
        self.assertEqual(self.read(self.fast, min_delay=0), self.read(self.fast))
        self.assertEqual(self.read(self.slow, min_delay=6),
                         {"status": "complete", "events": [], "count": 0})

    def test_requires_both_timestamps(self):
        for field in ("knownAt", "occurredAt"):
            with self.subTest(field=field):
                self.assertEqual(self.read(self.fast, fields={field}, min_delay=0),
                                 {"status": "restricted"})

    def test_short_delays_cannot_hide_incomplete_or_restricted_results(self):
        self.assertEqual(self.read(self.fast, coverage="timeout", min_delay=5),
                         {"status": "partial", "reason": "timeout"})
        self.assertEqual(self.read(dict(self.fast, reference="c"), min_delay=5),
                         {"status": "restricted"})
        short = dict(self.slow, knownAt=13)
        self.assertEqual(self.read(short, self.slow, deduplicate=True, min_delay=5),
                         {"status": "partial", "reason": "replica_conflict"})
        self.assertEqual(self.read(dict(short, source="edge"), self.slow,
                                   reference="b", min_delay=5),
                         {"status": "partial", "reason": "ambiguous_source"})

    def test_invalid_minimum(self):
        for value in (-1, False, True, 1.0, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(min_delay=value)
