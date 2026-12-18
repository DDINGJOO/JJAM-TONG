"""Order synthetic security events by source before applying limits."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceOrderTest(unittest.TestCase):
    east = {"source": "east", "reference": "b", "occurredAt": 4, "knownAt": 7}
    later = dict(east, reference="a", occurredAt=6)
    west = dict(east, source="west", occurredAt=1)

    def read(self, fields=None, **options):
        scope = Scope("north", "lab", "queue")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("east", "a"), ("east", "b"), ("west", "b")}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": row} for row in (self.later, self.west, self.east))
        return query_security_events(events, {scope: grant}, scope, 0, 10, 12,
                                     coverage="complete", order_by="source", **options)

    def test_only_source_direction_changes(self):
        for reverse, rows in ((False, [self.east, self.later, self.west]),
                              (True, [self.west, self.east, self.later])):
            self.assertEqual(self.read(latest_first=reverse),
                             {"status": "complete", "events": rows, "count": 3})

    def test_limits_follow_sorting(self):
        self.assertEqual(self.read(limit=1),
                         {"status": "truncated", "events": [self.east], "count": 1})
        self.assertEqual(self.read(per_source_limit=1, latest_first=True),
                         {"status": "truncated", "events": [self.west, self.east], "count": 2})

    def test_requires_source_access(self):
        self.assertEqual(self.read(fields={"reference"}), {"status": "restricted"})
        self.assertEqual(self.read(fields={"source"}, limit=1)["events"], [{"source": "east"}])
