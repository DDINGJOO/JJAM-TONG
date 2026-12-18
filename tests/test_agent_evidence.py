"""Synthetic point reads for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("lab", "east", "audio", "b1", 5)
        self.origin = dict(source="archive", originalRef="traces/8", version="2", collectedAt=7)
        self.row = dict(self.origin, scope=self.scope, payload="hidden")

    def read(self, *rows, coverage="complete", limit=1):
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage=coverage, limit=limit)

    def test_every_scope_component_limits_both_access_and_matches(self):
        for field, value in zip(Scope._fields, ("other", "west", "video", "b2", 6)):
            with self.subTest(field=field):
                other = self.scope._replace(**{field: value})
                row = dict(self.row, scope=other, originalRef="elsewhere")
                denied = query_agent_evidence([row], {self.scope: True}, other)
                self.assertEqual(denied, {"status": "authorization-restricted", "records": []})
                result = self.read(row, self.row)
                self.assertEqual(result["status"], "complete")
                self.assertEqual(result["records"], [self.origin])
                self.assertEqual(result["scope"], self.scope)

    def test_permission_must_be_explicit(self):
        for grant in (False, None, "yes", 1):
            result = query_agent_evidence([self.row], {self.scope: grant}, self.scope)
            self.assertEqual(result["status"], "authorization-restricted")
            self.assertEqual(result["records"], [])

    def test_empty_scan_requires_complete_coverage(self):
        self.assertEqual(self.read()["status"], "no-data")
        for coverage in ("missing", "expired", "partial", "unknown"):
            result = self.read(coverage=coverage)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["gaps"], [coverage])

    def test_truncation_preserves_independent_gaps(self):
        second = dict(self.row, originalRef="traces/9")
        for key in ("source", "originalRef", "version"):
            broken = dict(self.row, **{key: " "})
            result = self.read(self.row, second, broken, coverage="partial")
            self.assertEqual(result["status"], "truncated")
            self.assertEqual(result["records"], [self.origin])
            self.assertEqual(result["gaps"], ["missing-origin", "partial"])
            self.assertEqual(self.read(broken)["status"], "partial")
            self.assertEqual(self.read(broken)["records"], [])

    def test_unknown_collection_time_keeps_reference(self):
        result = self.read(dict(self.row, collectedAt=None))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["freshness-unknown"])
        self.assertEqual(result["records"], [dict(self.origin, collectedAt=None)])

    def test_invalid_limit(self):
        for limit in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                self.read(self.row, limit=limit)
