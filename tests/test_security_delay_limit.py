"""Limits by elapsed seconds on synthetic event snapshots."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityDelayLimitTest(unittest.TestCase):
    def read(self, *rows, fields=None, **options):
        scope = Scope("west", "test", "inventory")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {(source, ref) for source, ref, _, _ in rows}}
        if fields is not None:
            grant["fields"] = fields
        events = [{"scope": scope, "origin": {"source": source, "reference": ref,
                   "occurredAt": occurred, "knownAt": known}}
                  for source, ref, occurred, known in rows]
        return query_security_events(events, {scope: grant}, scope, 0, 10, 20,
                                     coverage="complete", **options)

    def test_nonadjacent_equal_delays_share_cap_after_sorting(self):
        rows = ("x", "a", 1, 5), ("y", "b", 2, 2), ("z", "c", 3, 7)
        result = self.read(*rows, latest_first=True, per_delay_limit=1)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["count"], 2)
        self.assertEqual([row["reference"] for row in result["events"]], ["c", "b"])
        default = self.read(*rows)
        self.assertEqual(default["count"], 3)
        self.assertEqual(default["status"], "complete")
        self.assertEqual(self.read(*rows, per_delay_limit=2), default)

    def test_knowledge_then_delay_then_overall(self):
        rows = (("x", "a", 1, 5), ("x", "b", 2, 5), ("y", "c", 3, 6),
                ("y", "d", 4, 8), ("z", "e", 5, 7), ("z", "f", 9, 9))
        result = self.read(*rows, per_known_limit=1, per_delay_limit=1, limit=3)
        self.assertEqual([row["reference"] for row in result["events"]], ["a", "c", "e"])

    def test_both_timestamps_required_and_sufficient(self):
        for field in ("knownAt", "occurredAt"):
            with self.subTest(field=field):
                self.assertEqual(self.read(fields={field}, per_delay_limit=1),
                                 {"status": "restricted"})
        result = self.read(("x", "a", 1, 4), ("y", "b", 2, 5),
                           fields={"occurredAt", "knownAt"}, per_delay_limit=1)
        self.assertEqual(result, {"status": "truncated", "count": 1,
                                  "events": [{"occurredAt": 1, "knownAt": 4}]})

    def test_invalid_origin_remains_partial(self):
        result = self.read(("x", "a", 1, 4), ("y", "b", 2, None), per_delay_limit=1)
        self.assertEqual(result, {"status": "partial", "reason": "invalid_origin"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(per_delay_limit=value)
