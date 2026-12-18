"""Order synthetic late arrivals by the time they became known."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityKnownOrderTest(unittest.TestCase):
    late = {"source": "east", "reference": "a", "occurredAt": 1, "knownAt": 9}
    early = dict(late, occurredAt=5, knownAt=7)

    def read(self, *origins, current=True, fields=None, **options):
        scope = Scope("north", "lab", "queue")
        grant = {"original": True, "current": current, "mapped": True,
                 "references": {("east", "a"), ("west", "a"), ("east", "b")}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 6, 9,
                                     coverage="complete", known_since=6, **options)

    def test_default_and_known_order_choose_different_rows(self):
        for options in ({}, {"order_by": "occurredAt"}):
            self.assertEqual(self.read(self.early, self.late, limit=1, **options),
                             {"status": "truncated", "events": [self.late], "count": 1})
        self.assertEqual(self.read(self.late, self.early, order_by="knownAt", limit=1),
                         {"status": "truncated", "events": [self.early], "count": 1})

    def test_latest_known_keeps_ties_ascending_before_limit(self):
        tied = [self.late, dict(self.late, occurredAt=2),
                dict(self.late, source="west"), dict(self.late, reference="b")]
        result = self.read(self.early, *reversed(tied), order_by="knownAt",
                           latest_first=True, limit=4)
        self.assertEqual(result, {"status": "truncated", "events": tied, "count": 4})

    def test_requires_current_access_and_known_field(self):
        for options in ({"current": False}, {"fields": {"reference"}}):
            self.assertEqual(self.read(self.late, order_by="knownAt", **options),
                             {"status": "restricted"})
        self.assertEqual(self.read(self.late, order_by="knownAt", fields={"knownAt"}),
                         {"status": "complete", "events": [{"knownAt": 9}], "count": 1})

    def test_invalid_order_is_restricted(self):
        for value in (None, False, "reference", ["knownAt"]):
            with self.subTest(value=value):
                self.assertEqual(self.read(self.late, order_by=value), {"status": "restricted"})
