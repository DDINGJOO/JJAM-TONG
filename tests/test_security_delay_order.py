"""Order synthetic security events by delay before limiting results."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityDelayOrderTest(unittest.TestCase):
    slow = {"source": "east", "reference": "a", "occurredAt": 2, "knownAt": 8}
    fast = dict(slow, occurredAt=9, knownAt=10)

    def read(self, *origins, fields=None, coverage="complete", **options):
        scope = Scope("south", "lab", "queue")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("east", "a"), ("west", "a"), ("east", "b")}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 12,
                                     coverage=coverage, order_by="delay", **options)

    def test_delay_precedes_limit_in_both_directions(self):
        middle = dict(self.slow, occurredAt=1, knownAt=4)
        for descending, expected in ((False, self.fast), (True, self.slow)):
            result = self.read(middle, self.slow, self.fast, latest_first=descending, limit=1)
            self.assertEqual(result, {"status": "truncated", "events": [expected], "count": 1})

    def test_equal_delays_keep_ascending_ties(self):
        tied = [self.slow, dict(self.slow, occurredAt=3, knownAt=9),
                dict(self.slow, source="west"), dict(self.slow, reference="b")]
        for descending in (False, True):
            result = self.read(*reversed(tied), latest_first=descending)
            self.assertEqual(result["events"], tied)

    def test_requires_both_timestamps_without_projecting_delay(self):
        for fields in ({"occurredAt"}, {"knownAt"}):
            self.assertEqual(self.read(self.slow, fields=fields), {"status": "restricted"})
        result = self.read(self.slow, fields={"occurredAt", "knownAt"})
        self.assertEqual(result["events"], [{"occurredAt": 2, "knownAt": 8}])

    def test_gap_suppresses_ranked_events(self):
        self.assertEqual(self.read(self.fast, self.slow, coverage="unknown", limit=1),
                         {"status": "partial", "reason": "gap"})
