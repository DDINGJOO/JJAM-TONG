"""Latest-first selection of synthetic events by occurrence time."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityLatestTest(unittest.TestCase):
    newest = {"source": "east", "reference": "a", "occurredAt": 3, "knownAt": 4}
    oldest = dict(newest, occurredAt=1, knownAt=8)

    def read(self, *origins, **options):
        scope = Scope("north", "lab", "dispatch")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {("east", "a"), ("west", "a"), ("east", "b")}}
        events = ({"scope": scope, "origin": origin} for origin in origins)
        return query_security_events(events, {scope: grant}, scope, 0, 9, 9,
                                     coverage="complete", **options)

    def test_default_and_false_keep_oldest_first(self):
        for options in ({}, {"latest_first": False}):
            result = self.read(self.newest, self.oldest, **options)
            self.assertEqual(result, {"status": "complete", "count": 2,
                                      "events": [self.oldest, self.newest]})

    def test_latest_keeps_reference_source_and_known_time_ascending(self):
        tied = [self.newest, dict(self.newest, knownAt=5),
                dict(self.newest, source="west"), dict(self.newest, reference="b")]
        result = self.read(self.oldest, *reversed(tied), latest_first=True, limit=4)
        self.assertEqual(result, {"status": "truncated", "count": 4, "events": tied})

    def test_denied_older_event_beyond_limit_suppresses_results(self):
        denied = dict(self.oldest, source="private")
        self.assertEqual(self.read(self.newest, denied, latest_first=True, limit=1),
                         {"status": "restricted"})

    def test_non_boolean_flags_are_restricted(self):
        for flag in (0, 1, "false", None):
            with self.subTest(flag=flag):
                self.assertEqual(self.read(self.newest, latest_first=flag),
                                 {"status": "restricted"})
