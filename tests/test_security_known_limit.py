"""Limits by knowledge timestamp on synthetic event snapshots."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityKnownLimitTest(unittest.TestCase):
    def read(self, *rows, fields=None, **options):
        scope = Scope("north", "test", "catalog")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {(source, ref) for source, ref, _, _ in rows}}
        if fields is not None:
            grant["fields"] = fields
        events = []
        for source, ref, occurred, known in rows:
            origin = {"source": source, "reference": ref, "occurredAt": occurred}
            if known is not None:
                origin["knownAt"] = known
            events.append({"scope": scope, "origin": origin})
        return query_security_events(events, {scope: grant}, scope, 0, 10, 20,
                                     coverage="complete", **options)

    def test_nonadjacent_late_arrivals_share_cap_after_sorting(self):
        rows = ("x", "a", 1, 20), ("y", "b", 2, 15), ("z", "c", 3, 20)
        result = self.read(*rows, latest_first=True, per_known_limit=1)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["count"], 2)
        self.assertEqual([row["reference"] for row in result["events"]], ["c", "b"])
        default = self.read(*rows)
        self.assertEqual(default["count"], 3)
        self.assertEqual(default["status"], "complete")
        self.assertEqual(self.read(*rows, per_known_limit=2), default)

    def test_occurrence_then_knowledge_then_overall(self):
        rows = (("x", "a", 1, 11), ("x", "b", 1, 12), ("y", "c", 2, 12),
                ("z", "d", 3, 12), ("x", "e", 4, 13), ("y", "f", 5, 14))
        result = self.read(*rows, per_occurrence_limit=1, per_known_limit=1, limit=3)
        self.assertEqual([row["reference"] for row in result["events"]], ["a", "c", "e"])

    def test_known_access_required_and_sufficient(self):
        self.assertEqual(self.read(fields={"occurredAt"}, per_known_limit=1),
                         {"status": "restricted"})
        result = self.read(("x", "a", 1, 12), ("y", "b", 2, 12),
                           fields={"knownAt"}, per_known_limit=1)
        self.assertEqual(result, {"status": "truncated", "count": 1, "events": [{"knownAt": 12}]})

    def test_missing_known_at_remains_partial_even_after_limit(self):
        result = self.read(("x", "a", 1, 12), ("y", "b", 2, None), per_known_limit=1, limit=1)
        self.assertEqual(result, {"status": "partial", "reason": "invalid_origin"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(per_known_limit=value)
