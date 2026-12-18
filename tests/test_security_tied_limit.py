"""Stable selection when synthetic security events share a time and reference."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityTiedLimitTest(unittest.TestCase):
    first = {"source": "east", "reference": "r", "occurredAt": 1, "knownAt": 3}
    later = dict(first, knownAt=4)
    other = dict(first, source="west", knownAt=2)

    def read(self, *origins):
        scope = Scope("south", "lab", "orders")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("east", "r"), ("west", "r")}}
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 5, 5,
                                     coverage="complete", limit=1)

    def test_source_then_known_time_break_ties_before_limit(self):
        rows = (self.first, self.later, self.other)
        expected = {"status": "truncated", "events": [self.first], "count": 1}
        self.assertEqual(self.read(*rows), expected)
        self.assertEqual(self.read(*reversed(rows)), expected)

    def test_denied_tie_beyond_limit_suppresses_rows(self):
        denied = dict(self.first, source="west-private")
        self.assertEqual(self.read(self.first, denied), {"status": "restricted"})
