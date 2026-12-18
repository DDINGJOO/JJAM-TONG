"""Occurrence limits on synthetic event snapshots."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityOccurrenceLimitTest(unittest.TestCase):
    def read(self, *rows, fields=None, **options):
        scope = Scope("east", "test", "ledger")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {(source, ref) for source, ref, _, _ in rows}}
        if fields is not None:
            grant["fields"] = fields
        events = [{"scope": scope, "origin": {"source": source, "reference": ref,
                                              "occurredAt": occurred, "knownAt": known}}
                  for source, ref, occurred, known in rows]
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage="complete", **options)

    def test_nonadjacent_occurrences_share_cap_after_sorting(self):
        rows = ("a", "x", 1, 3), ("b", "y", 2, 4), ("c", "z", 1, 5)
        result = self.read(*rows, order_by="knownAt", latest_first=True, per_occurrence_limit=1)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["count"], 2)
        self.assertEqual([row["reference"] for row in result["events"]], ["z", "y"])
        default = self.read(*rows)
        self.assertEqual(default["count"], 3)
        self.assertEqual(default["status"], "complete")
        self.assertEqual(self.read(*rows, per_occurrence_limit=2), default)

    def test_source_then_occurrence_then_overall(self):
        rows = (("a", "a", 1, 1), ("a", "b", 2, 2), ("b", "c", 2, 2),
                ("c", "d", 2, 2), ("d", "e", 3, 3), ("e", "f", 4, 4))
        result = self.read(*rows, per_source_limit=1, per_occurrence_limit=1, limit=3)
        self.assertEqual([row["reference"] for row in result["events"]], ["a", "c", "e"])

    def test_occurrence_access_required_and_sufficient(self):
        self.assertEqual(self.read(fields={"knownAt"}, per_occurrence_limit=1),
                         {"status": "restricted"})
        result = self.read(("a", "x", 1, 2), ("b", "y", 1, 3),
                           fields={"occurredAt"}, per_occurrence_limit=1)
        self.assertEqual(result, {"status": "truncated", "count": 1, "events": [{"occurredAt": 1}]})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(per_occurrence_limit=value)
