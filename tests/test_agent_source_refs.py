"""Select original references independently for synthetic sources in #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceRefsTest(unittest.TestCase):
    scope = Scope("lab", "west", "meter", "build-8", 12)
    row = dict(scope=scope, source="probe", originalRef="R/a", version="2", collectedAt=12)
    other = dict(row, source="archive", originalRef="R/A")
    refs = {"probe": "R/a", "archive": "R/A"}

    def read(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope, limit=1,
                                   source_coverage={"probe": "complete", "archive": "complete"},
                                   **options)

    def test_exact_refs_before_versions_and_limits(self):
        rows = [dict(self.row, originalRef="R/A", version="1"), self.row,
                dict(self.row, originalRef="R/ab"), dict(self.other, version="1"),
                self.other, dict(self.other, originalRef=None)]
        result = self.read(rows, source_refs=self.refs,
                           source_versions={"probe": "2", "archive": "2"})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["sources"]["probe"]["gaps"], [])
        self.assertEqual(result["sources"]["archive"]["gaps"],
                         ["missing-origin", "version-mismatch"])
        for source, ref in self.refs.items():
            records = result["sources"][source]["records"]
            self.assertEqual([(r["originalRef"], r["version"]) for r in records], [(ref, "2")])
        self.assertEqual(self.read(rows)["status"], "truncated")

    def test_invalid_or_missing_refs_fail_before_scan(self):
        for refs in ("R/a", {"probe": "R/a"}, {"probe": "R/a", "archive": None},
                     {"probe": " ", "archive": "R/A"}, {"probe": 2, "archive": "R/A"}):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                self.read(None, source_refs=refs)

    def test_only_authorized_sources_require_refs(self):
        result = self.read([self.row, self.other], source_grants={"probe": True},
                           source_refs={"probe": "R/a "})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["probe"])
        self.assertEqual(result["sources"]["probe"]["status"], "no-data")
        self.assertEqual(self.read(None, source_grants={}, source_refs={}),
                         {"status": "authorization-restricted", "records": []})
