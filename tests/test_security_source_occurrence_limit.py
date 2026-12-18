"""Bound synthetic events per source and occurrence second."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceOccurrenceLimitTest(unittest.TestCase):
    def read(self, *rows, fields=None, **options):
        scope = Scope("north", "test", "catalog")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {(source, ref) for source, ref, _, _ in rows}}
        if fields is not None:
            grant["fields"] = fields
        events = [{"scope": scope, "origin": {"source": source, "reference": ref,
                   "occurredAt": occurred, "knownAt": known}}
                  for source, ref, occurred, known in rows]
        return query_security_events(events, {scope: grant}, scope, 0, 10, 20,
                                     coverage="complete", **options)

    def test_sorted_nonadjacent_rows_share_only_the_same_source_and_second(self):
        rows = (("x", "a", 1, 2), ("y", "b", 1, 3), ("x", "c", 1, 4), ("x", "d", 2, 5))
        result = self.read(*rows, order_by="knownAt", latest_first=True,
                           per_source_occurrence_limit=1)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["count"], 3)
        self.assertEqual([row["reference"] for row in result["events"]], ["d", "c", "b"])
        self.assertEqual(self.read(*rows, per_source_occurrence_limit=2), self.read(*rows))

    def test_delay_then_source_occurrence_then_overall_limit(self):
        rows = (("y", "a", 1, 2), ("x", "b", 2, 3), ("x", "c", 2, 4),
                ("x", "d", 2, 5), ("z", "e", 3, 7), ("z", "f", 4, 9))
        result = self.read(*rows, per_delay_limit=1, per_source_occurrence_limit=1, limit=3)
        self.assertEqual([row["reference"] for row in result["events"]], ["a", "c", "e"])

    def test_both_grouping_fields_required_and_sufficient(self):
        for field in ("source", "occurredAt"):
            with self.subTest(field=field):
                self.assertEqual(self.read(fields={field}, per_source_occurrence_limit=1),
                                 {"status": "restricted"})
        result = self.read(("x", "a", 1, 2), ("x", "b", 1, 3),
                           fields={"source", "occurredAt"}, per_source_occurrence_limit=1)
        self.assertEqual(result, {"status": "truncated", "count": 1,
                                  "events": [{"source": "x", "occurredAt": 1}]})

    def test_invalid_origin_beyond_cap_remains_partial(self):
        result = self.read(("x", "a", 1, 2), ("x", "b", 1, None),
                           per_source_occurrence_limit=1)
        self.assertEqual(result, {"status": "partial", "reason": "invalid_origin"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "per_source_occurrence_limit"):
                self.read(per_source_occurrence_limit=value)
