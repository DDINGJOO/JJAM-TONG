"""Independent original versions at one synthetic point for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceVersionsTest(unittest.TestCase):
    scope = Scope("orchard", "north", "press", "build-3", 9)
    row = dict(scope=scope, source="scale", version="V2", originalRef="a", collectedAt=9)
    other = dict(row, source="ledger", version="v2", originalRef="b")

    def read(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"scale": "complete", "ledger": "complete"},
                                   **options)

    def test_each_version_filters_before_counting_and_preserves_late_gaps(self):
        rows = [dict(self.row, version="v2"), self.other, self.row,
                dict(self.other, originalRef="c"), dict(self.other, version=None)]
        result = self.read(rows, limit=1, source_versions={"scale": "V2", "ledger": "v2"})
        self.assertEqual(result["status"], "truncated")
        for source, status, gap, ref in (("scale", "partial", "version-mismatch", "a"),
                                         ("ledger", "truncated", "missing-origin", "b")):
            group = result["sources"][source]
            self.assertEqual(group["status"], status)
            self.assertEqual(group["gaps"], [gap])
            self.assertEqual([record["originalRef"] for record in group["records"]], [ref])
        self.assertEqual(self.read(rows, limit=1)["sources"]["scale"]["status"], "truncated")

    def test_missing_or_invalid_versions_fail_before_scan(self):
        for versions in ("V2", {"scale": "V2"}, {"scale": "V2", "ledger": None},
                         {"scale": "  ", "ledger": "v2"}, {"scale": 2, "ledger": "v2"}):
            with self.subTest(versions=versions), self.assertRaises(ValueError):
                self.read(None, source_versions=versions)

    def test_revocation_precedes_version_selection(self):
        grants = {"scale": True, "ledger": False}
        for versions in ({"scale": "V2"}, {"scale": "V2", "ledger": "v2"}):
            result = self.read([self.row, self.other], source_grants=grants,
                               source_versions=versions)
            self.assertEqual(list(result["sources"]), ["scale"])
            self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.read(None, source_grants={}, source_versions={}),
                         {"status": "authorization-restricted", "records": []})
