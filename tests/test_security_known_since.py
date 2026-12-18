"""Late arrivals in a previously queried synthetic occurrence window."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityKnownSinceTest(unittest.TestCase):
    previous = {"source": "audit", "reference": "a", "occurredAt": 10, "knownAt": 30}
    late = dict(previous, reference="b", occurredAt=19, knownAt=40)

    def read(self, *origins, current=True, coverage="complete", **options):
        scope = Scope("west", "lab", "ledger")
        grant = {"original": True, "current": current, "mapped": True,
                 "references": {("audit", "a"), ("audit", "b")}}
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 10, 20, 40,
                                     coverage=coverage, **options)

    def test_intersects_occurrence_and_knowledge_windows_before_limit(self):
        origins = (self.previous, self.late, dict(self.late, occurredAt=9),
                   dict(self.late, occurredAt=20), dict(self.late, knownAt=41))
        self.assertEqual(self.read(*origins),
                         {"status": "complete", "events": [self.previous, self.late], "count": 2})
        self.assertEqual(self.read(*origins, known_since=30, limit=1),
                         {"status": "complete", "events": [self.late], "count": 1})
        self.assertEqual(self.read(self.previous, known_since=30),
                         {"status": "complete", "events": [], "count": 0})

    def test_revocation_and_gap_do_not_look_empty(self):
        self.assertEqual(self.read(self.previous, known_since=30, current=False),
                         {"status": "restricted"})
        self.assertEqual(self.read(self.previous, known_since=30, coverage="unknown"),
                         {"status": "partial", "reason": "gap"})

    def test_invalid_lower_bound(self):
        for value in (True, 30.0, "30", 40, 41):
            with self.subTest(known_since=value), self.assertRaises(ValueError):
                self.read(known_since=value)
