"""Bound synthetic events per source and collection delay."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceDelayTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("west", "test", "ledger")
        rows = (("x", "a", 1, 5), ("x", "b", 2, 6), ("y", "c", 3, 7),
                ("x", "d", 4, 6), ("x", "e", 5, 7), ("x", "f", 8, 8))
        self.events = [{"scope": self.scope, "origin": {
            "source": source, "reference": ref, "occurredAt": occurred, "knownAt": known}}
            for source, ref, occurred, known in rows]
        self.grant = {"original": True, "current": True, "mapped": True,
                      "references": {(source, ref) for source, ref, _, _ in rows}}

    def read(self, **options):
        return query_security_events(self.events, {self.scope: self.grant}, self.scope,
                                     0, 10, 20, coverage="complete", **options)

    def test_cap_separates_sources_and_delays_in_sorted_order(self):
        result = self.read(per_source_delay_limit=1, latest_first=True)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["count"], 4)
        self.assertEqual([row["reference"] for row in result["events"]], ["f", "e", "c", "b"])
        self.assertEqual(self.read(per_source_delay_limit=2), self.read())

    def test_after_source_known_limit_and_before_overall_limit(self):
        result = self.read(per_source_known_limit=1, per_source_delay_limit=1, limit=3)
        self.assertEqual([row["reference"] for row in result["events"]], ["a", "c", "e"])

    def test_requires_only_grouping_fields(self):
        fields = {"source", "occurredAt", "knownAt"}
        for missing in fields:
            with self.subTest(missing=missing):
                self.grant["fields"] = fields - {missing}
                self.assertEqual(self.read(per_source_delay_limit=1), {"status": "restricted"})
        self.grant["fields"] = fields
        self.assertEqual(self.read(per_source_delay_limit=1, limit=1),
                         {"status": "truncated", "count": 1,
                          "events": [{"source": "x", "occurredAt": 1, "knownAt": 5}]})

    def test_empty_and_invalid_origin(self):
        self.assertEqual(self.read(per_source_delay_limit=1, min_delay=5),
                         {"status": "complete", "events": [], "count": 0})
        del self.events[-1]["origin"]["occurredAt"]
        self.assertEqual(self.read(per_source_delay_limit=1, limit=1),
                         {"status": "partial", "reason": "invalid_origin"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "per_source_delay_limit"):
                self.read(per_source_delay_limit=value)
