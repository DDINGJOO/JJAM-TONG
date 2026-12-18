"""Individual source/reference caps on sorted synthetic security events."""

import unittest
from types import MappingProxyType

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairLimitsTest(unittest.TestCase):
    rows = [{"source": source, "reference": ref, "occurredAt": i, "knownAt": 9}
            for i, (source, ref) in enumerate(
                [("edge", "x")] * 2 + [("db", "x")] * 2
                + [("edge", "y")] * 2 + [("db", "y")] * 3)]

    def read(self, *rows, fields=None, **options):
        scope = Scope("north", "test", "ledger")
        grant = {"original": True, "current": True, "mapped": True,
                 "references": {(row["source"], row["reference"]) for row in self.rows}}
        if fields is not None:
            grant["fields"] = fields
        events = ({"scope": scope, "origin": row} for row in rows)
        return query_security_events(events, {scope: grant}, scope, 0, 10, 10,
                                     coverage="complete", **options)

    def test_sorted_caps_leave_crossed_pairs_intact(self):
        limits = MappingProxyType({("edge", "x"): 1, ("db", "y"): 2})
        result = self.read(*self.rows, latest_first=True, pair_limits=limits)
        self.assertEqual(result, {"status": "truncated", "count": 7,
                                  "events": [self.rows[i] for i in (8, 7, 5, 4, 3, 2, 1)]})

    def test_common_cap_still_applies_before_reference_and_total_limits(self):
        limits = {("edge", "x"): 1, ("db", "y"): 3}
        result = self.read(*self.rows, pair_limits=limits, per_pair_limit=2)
        self.assertEqual(result["events"], self.rows[:1] + self.rows[2:8])
        result = self.read(*self.rows, pair_limits=limits, per_reference_limit=2, limit=3)
        self.assertEqual(result, {"status": "truncated", "count": 3,
                                  "events": [self.rows[i] for i in (0, 2, 4)]})

    def test_cap_requires_both_fields_and_cannot_grant_access(self):
        for fields in ({"source"}, {"reference"}):
            self.assertEqual(self.read(fields=fields, pair_limits={("edge", "x"): 1}),
                             {"status": "restricted"})
        hidden = dict(self.rows[0], reference="hidden")
        self.assertEqual(self.read(self.rows[0], hidden, pair_limits={("edge", "hidden"): 1},
                                   limit=1), {"status": "restricted"})

    def test_empty_and_exact_fit_are_complete(self):
        for rows in ([], self.rows[:2]):
            self.assertEqual(self.read(*rows, pair_limits={("edge", "x"): 2}),
                             {"status": "complete", "events": rows, "count": len(rows)})

    def test_invalid_pair_limits(self):
        for limits in ({}, [], 1, {"xy": 1}, {("db",): 1}, {("db", "x", "y"): 1},
                       {(" ", "x"): 1}, {("db", ""): 1}, {(1, "x"): 1}, {("db", 2): 1},
                       {("db", "x"): 0}, {("db", "x"): -1}, {("db", "x"): True},
                       {("db", "x"): 1.5}, {("db", "x"): "2"}, {("db", "x"): None}):
            with self.subTest(limits=limits), self.assertRaisesRegex(ValueError, "pair_limits"):
                self.read(pair_limits=limits)
