"""Reference limits across synthetic security event sources."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityReferenceLimitTest(unittest.TestCase):
    def read(self, *pairs, fields=None, **options):
        scope = Scope("north", "test", "archive")
        grant = {"original": True, "current": True, "mapped": True, "references": set(pairs)}
        if fields is not None:
            grant["fields"] = fields
        events = [{"scope": scope, "origin": {"source": source, "reference": ref,
                                              "occurredAt": time, "knownAt": time}}
                  for time, (source, ref) in enumerate(pairs)]
        return query_security_events(reversed(events), {scope: grant}, scope, 0, 10, 10,
                                     coverage="complete", **options)

    def test_sorted_rows_share_a_reference_cap_across_sources(self):
        pairs = ("a", "x"), ("b", "x"), ("a", "y")
        result = self.read(*pairs, per_reference_limit=1, latest_first=True)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["count"], 2)
        self.assertEqual([row["occurredAt"] for row in result["events"]], [2, 1])
        self.assertEqual(self.read(*pairs, per_reference_limit=2)["status"], "complete")

    def test_pair_then_reference_then_source_then_overall(self):
        pairs = ("a", "x"), ("a", "x"), ("b", "x"), ("c", "x"), ("c", "y"), ("d", "z")
        result = self.read(*pairs, per_pair_limit=1, per_reference_limit=2,
                           per_source_limit=1, limit=3)
        self.assertEqual([row["occurredAt"] for row in result["events"]], [0, 2, 4])

    def test_reference_access_required_and_sufficient(self):
        self.assertEqual(self.read(fields={"source"}, per_reference_limit=1),
                         {"status": "restricted"})
        self.assertEqual(self.read(("a", "x"), ("b", "x"), fields={"reference"},
                                   per_reference_limit=1),
                         {"status": "truncated", "events": [{"reference": "x"}], "count": 1})

    def test_requires_positive_integer(self):
        for value in (0, -1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(per_reference_limit=value)
