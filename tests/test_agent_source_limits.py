"""Per-source record limits at one synthetic point for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceLimitsTest(unittest.TestCase):
    scope = Scope("harbor", "west", "dock", "b8", 5)
    row = dict(scope=scope, source="tide", originalRef="r1", version="2", collectedAt=5)

    def read(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"tide": "complete", "wind": "complete"},
                                   **options)

    def test_independent_caps_keep_late_gaps(self):
        rows = [dict(self.row, source=source, originalRef=ref)
                for ref in ("r1", "r2", "r3") for source in ("wind", "tide")]
        rows.append(dict(self.row, version=""))
        result = self.read(rows, limit=2, source_limits={"tide": 1, "wind": 8})
        self.assertEqual(result["status"], "truncated")
        for source, refs, gaps in (("tide", ["r1"], ["missing-origin"]),
                                   ("wind", ["r1", "r2"], [])):
            group = result["sources"][source]
            self.assertEqual(group["limit"], len(refs))
            self.assertEqual([row["originalRef"] for row in group["records"]], refs)
            self.assertEqual(group["status"], "truncated")
            self.assertEqual(group["gaps"], gaps)

    def test_invalid_or_missing_limits_fail_before_scan(self):
        for limits in (1, {"wind": 1}, {"wind": 1, "tide": 0},
                       {"wind": True, "tide": 1}, {"wind": 1, "tide": 3.5}):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                self.read(None, source_limits=limits)
        for limit in (True, 0, 3.5):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.read(None, limit=limit, source_limits={"wind": 1, "tide": 1})

    def test_revoked_source_needs_no_limit_and_cannot_be_restored_by_one(self):
        rows = [self.row, dict(self.row, source="wind")]
        grants = {"tide": True, "wind": False}
        result = self.read(rows, source_grants=grants, source_limits={"tide": 1})
        self.assertEqual(list(result["sources"]), ["tide"])
        self.assertEqual(result["sources"]["tide"]["status"], "complete")
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(result, self.read(rows, source_grants=grants,
                                           source_limits={"tide": 1, "wind": 5}))
        self.assertEqual(result, self.read(rows, source_grants=grants, limit=1))
