"""Synthetic source grants for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceGrantsTest(unittest.TestCase):
    scope = Scope("studio", "west", "render", "v2", 5)
    row = dict(scope=scope, source="frames", originalRef="clip/3", version="2", collectedAt=6)
    coverage = {"frames": "complete", "audio": "expired"}
    denied = {"status": "authorization-restricted", "records": []}

    def read(self, rows, **kwargs):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, limit=1, **kwargs)

    def test_all_granted_preserves_response_and_revocation_applies_immediately(self):
        grants = {"frames": True, "audio": True}
        rows = [self.row, dict(self.row, source="audio", originalRef="mix/9")]
        full = self.read(rows)
        self.assertEqual(self.read(rows, source_grants=grants), full)
        grants["audio"] = False
        mixed = self.read(rows, source_grants=grants)
        self.assertEqual(mixed, {"scope": self.scope, "status": "partial",
                                 "gaps": ["authorization-restricted"],
                                 "sources": {"frames": full["sources"]["frames"]}})
        self.assertEqual(self.read(rows, source_grants={"frames": True}), mixed)

    def test_denied_before_scan_and_scope_grant_still_required(self):
        for grants in ({}, {"frames": 1, "audio": False}, {"other": True}):
            self.assertEqual(self.read(None, source_grants=grants), self.denied)
        result = query_agent_sources(None, {}, self.scope, source_coverage=self.coverage,
                                     source_grants={"frames": True})
        self.assertEqual(result, self.denied)

    def test_only_visible_rows_can_truncate(self):
        hidden = dict(self.row, source="audio")
        grants = {"frames": True}
        empty = self.read([], source_grants=grants)
        self.assertEqual(empty["status"], "partial")
        self.assertEqual(empty["sources"]["frames"]["status"], "no-data")
        self.assertEqual(self.read([hidden, hidden], source_grants=grants), empty)
        result = self.read([hidden, self.row, self.row], source_grants=grants)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["frames"])
