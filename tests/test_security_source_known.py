"""Bound synthetic events per source and knowledge timestamp."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceKnownLimitTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("west", "test", "inventory")
        rows = (("x", "a", 1, 8), ("y", "b", 2, 8), ("x", "c", 3, 8),
                ("x", "d", 3, 9), ("x", "e", 4, 9))
        self.events = [{"scope": self.scope, "origin": {
            "source": source, "reference": ref, "occurredAt": occurred, "knownAt": known}}
            for source, ref, occurred, known in rows]
        self.grant = {"original": True, "current": True, "mapped": True,
                      "references": {(source, ref) for source, ref, _, _ in rows}}

    def read(self, **options):
        return query_security_events(self.events, {self.scope: self.grant}, self.scope,
                                     0, 10, 20, coverage="complete", **options)

    def test_sorted_rows_share_a_cap_only_when_both_keys_match(self):
        result = self.read(per_source_known_limit=1, latest_first=True)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["count"], 3)
        self.assertEqual([row["reference"] for row in result["events"]], ["e", "c", "b"])
        full = self.read(per_source_known_limit=2)
        self.assertEqual(full["status"], "complete")
        self.assertEqual(full, self.read())

    def test_after_source_occurrence_and_before_total_limit(self):
        result = self.read(per_source_occurrence_limit=1, per_source_known_limit=1, limit=3)
        self.assertEqual([row["reference"] for row in result["events"]], ["a", "b", "e"])

    def test_only_grouping_fields_needed(self):
        for field in ("source", "knownAt"):
            with self.subTest(field=field):
                self.grant["fields"] = {field}
                self.assertEqual(self.read(per_source_known_limit=1), {"status": "restricted"})
        self.grant["fields"] = {"source", "knownAt"}
        self.assertEqual(self.read(per_source_known_limit=1, limit=1),
                         {"status": "truncated", "count": 1,
                          "events": [{"source": "x", "knownAt": 8}]})

    def test_missing_timestamp_beyond_limit_still_marks_partial(self):
        del self.events[-1]["origin"]["knownAt"]
        self.assertEqual(self.read(per_source_known_limit=1, limit=1),
                         {"status": "partial", "reason": "invalid_origin"})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "per_source_known_limit"):
                self.read(per_source_known_limit=value)
