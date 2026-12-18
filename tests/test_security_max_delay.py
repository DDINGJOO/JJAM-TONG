"""Inclusive discovery delay bounds for synthetic security events."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityMaxDelayTest(unittest.TestCase):
    late = dict(source="feed", reference="a", occurredAt=1, knownAt=8)
    on_time = dict(late, reference="b", occurredAt=2, knownAt=5)
    instant = dict(late, reference="c", occurredAt=4, knownAt=4)

    def read(self, *origins, fields=None, coverage="complete", **options):
        scope = Scope("west", "lab", "ledger")
        grant = dict(original=True, current=True, mapped=True,
                     references={("feed", "a"), ("feed", "b"), ("feed", "c")})
        if fields is not None:
            grant["fields"] = fields
        events = (dict(scope=scope, origin=origin) for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage=coverage, **options)

    def test_inclusive_bounds_before_limit(self):
        rows = (self.late, self.on_time, self.instant)
        self.assertEqual(self.read(*rows, min_delay=3, max_delay=3, limit=1),
                         dict(status="complete", events=[self.on_time], count=1))
        self.assertEqual(self.read(*rows, max_delay=0),
                         dict(status="complete", events=[self.instant], count=1))
        self.assertEqual(self.read(self.late, max_delay=6),
                         dict(status="complete", events=[], count=0))

    def test_requires_both_timestamps_and_granted_references(self):
        for field in ("occurredAt", "knownAt"):
            with self.subTest(field=field):
                self.assertEqual(self.read(self.late, fields={field}, max_delay=0),
                                 dict(status="restricted"))
        self.assertEqual(self.read(dict(self.late, reference="d"), max_delay=0),
                         dict(status="restricted"))

    def test_delay_cannot_hide_gaps_or_conflicts(self):
        self.assertEqual(self.read(self.late, coverage="unknown", max_delay=3),
                         dict(status="partial", reason="gap"))
        replica = dict(self.late, knownAt=4)
        self.assertEqual(self.read(self.late, replica, deduplicate=True, max_delay=3),
                         dict(status="partial", reason="replica_conflict"))

    def test_invalid_bounds(self):
        for value in (-1, False, True, 1.0, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(max_delay=value)
        with self.assertRaises(ValueError):
            self.read(min_delay=1, max_delay=0)
