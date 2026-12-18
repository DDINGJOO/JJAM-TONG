"""Group synthetic security events by authorized reference before limiting."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityReferenceOrderTest(unittest.TestCase):
    first = {"source": "east", "reference": "a", "occurredAt": 6, "knownAt": 8}
    early = dict(first, source="west", reference="b", occurredAt=1)
    tied = dict(early, source="east", occurredAt=3)
    later_known = dict(tied, knownAt=9)
    other_source = dict(tied, source="west", knownAt=5)

    def read(self, fields=None, current=True, order_by="referenceThenTime", **options):
        scope = Scope("north", "lab", "queue")
        grant = {"original": True, "current": current, "mapped": True,
                 "references": {("east", "a"), ("east", "b"), ("west", "b")}}
        if fields is not None:
            grant["fields"] = fields
        rows = (self.other_source, self.later_known, self.first, self.tied, self.early)
        events = ({"scope": scope, "origin": row} for row in rows)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 12,
                                     coverage="complete", order_by=order_by, **options)

    def test_reverse_preserves_time_source_and_known_time_ties(self):
        group = [self.early, self.tied, self.later_known, self.other_source]
        for reverse, rows in ((False, [self.first] + group), (True, group + [self.first])):
            self.assertEqual(self.read(latest_first=reverse),
                             {"status": "complete", "events": rows, "count": 5})

    def test_limits_follow_reference_order(self):
        self.assertEqual(self.read(per_source_limit=1),
                         {"status": "truncated", "events": [self.first, self.early], "count": 2})
        self.assertEqual(self.read(latest_first=True, limit=1, fields={"reference"}),
                         {"status": "truncated", "events": [{"reference": "b"}], "count": 1})

    def test_requires_current_reference_access(self):
        self.assertEqual(self.read(fields={"source"}), {"status": "restricted"})
        self.assertEqual(self.read(current=False), {"status": "restricted"})

    def test_plain_reference_key_remains_restricted(self):
        self.assertEqual(self.read(order_by="reference"), {"status": "restricted"})
