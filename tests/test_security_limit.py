"""Bounded output from synthetic security snapshots."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityLimitTest(unittest.TestCase):
    first = {"source": "feed", "reference": "a", "occurredAt": 1, "knownAt": 3}
    second = dict(first, reference="b", occurredAt=2)

    def read(self, *origins, limit=1, **options):
        scope = Scope("north", "lab", "inventory")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("feed", "a"), ("feed", "b")}}
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 4, 5,
                                     coverage="complete", limit=limit, **options)

    def test_limit_follows_sort_and_deduplication(self):
        self.assertEqual(self.read(self.second, self.first),
                         {"status": "truncated", "events": [self.first], "count": 1})
        self.assertEqual(self.read(self.first, self.first, deduplicate=True),
                         {"status": "complete", "events": [self.first], "count": 1})
        self.assertEqual(self.read(), {"status": "complete", "events": [], "count": 0})

    def test_later_conflict_or_denial_suppresses_rows(self):
        conflict = dict(self.second, knownAt=4)
        denied = dict(self.second, reference="private")
        self.assertEqual(self.read(self.first, self.second, conflict, deduplicate=True),
                         {"status": "partial", "reason": "replica_conflict"})
        self.assertEqual(self.read(self.first, self.second, denied),
                         {"status": "restricted"})

    def test_invalid_limit(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(limit=value), self.assertRaises(ValueError):
                self.read(limit=value)
