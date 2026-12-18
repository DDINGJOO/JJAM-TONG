"""Per-source limits on sorted synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceLimitTest(unittest.TestCase):
    first = {"source": "audit", "reference": "a", "occurredAt": 1, "knownAt": 4}
    second = dict(first, reference="b", occurredAt=2)
    third = dict(first, source="sensor", occurredAt=3)

    def read(self, *origins, fields=None, **options):
        scope = Scope("east", "lab", "catalog")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("audit", "a"), ("audit", "b"), ("sensor", "a")}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 5, 5,
                                     coverage="complete", **options)

    def test_source_cap_follows_sort_and_precedes_global_limit(self):
        rows = self.second, self.third, self.first
        self.assertEqual(self.read(*rows, per_source_limit=1, limit=2),
                         {"status": "truncated", "events": [self.first, self.third], "count": 2})
        self.assertEqual(self.read(*rows, per_source_limit=1, latest_first=True)["events"],
                         [self.third, self.second])
        self.assertEqual(self.read(*rows, limit=2)["events"], [self.first, self.second])

    def test_replicas_count_unless_deduplicated(self):
        rows = self.first, self.first, self.second
        self.assertEqual(self.read(*rows, per_source_limit=2),
                         {"status": "truncated", "events": [self.first, self.first], "count": 2})
        self.assertEqual(self.read(*rows, per_source_limit=2, deduplicate=True),
                         {"status": "complete", "events": [self.first, self.second], "count": 2})

    def test_source_field_required_only_for_source_cap(self):
        self.assertEqual(self.read(fields={"reference"}, per_source_limit=1),
                         {"status": "restricted"})
        self.assertEqual(self.read(self.first, fields={"reference"})["events"],
                         [{"reference": "a"}])

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(per_source_limit=value)
