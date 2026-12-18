"""Selective evidence kind output for synthetic sources in #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceIncludeKindTest(unittest.TestCase):
    scope = Scope("lab", "east", "ledger", "b9", 8)
    coverage = {"journal": "complete", "index": "complete"}

    def query(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, **options)

    def rows(self):
        return [dict(scope=self.scope, source=key, originalRef=key, version="9", collectedAt=7)
                for key in self.coverage]

    def test_missing_kind_only_affects_selected_source_by_default(self):
        rows = self.rows()
        default = self.query(rows)
        self.assertEqual(default["status"], "complete")
        self.assertEqual(self.query(rows, source_include_kind={"index": False}), default)
        result = self.query(rows, source_include_kind={"journal": True})
        self.assertEqual(result["status"], "partial")
        journal = result["sources"]["journal"]
        self.assertEqual(journal["records"][0]["kind"], "unknown")
        self.assertEqual(journal["gaps"], ["kind-unknown"])
        self.assertEqual(result["sources"]["index"], default["sources"]["index"])
        self.assertNotIn("kind", result["sources"]["index"]["records"][0])

    def test_filter_independently_and_keep_shared_projection(self):
        rows = [dict(row, kind="candidate") for row in self.rows()]
        rows.insert(0, dict(rows[0], kind="observed"))
        result = self.query(rows, expected_kind="candidate", source_include_kind={"index": True})
        self.assertEqual(len(result["sources"]["journal"]["records"]), 1)
        self.assertNotIn("kind", result["sources"]["journal"]["records"][0])
        self.assertEqual(result["sources"]["index"]["records"][0]["kind"], "candidate")
        shared = self.query(rows, include_kind=True, source_include_kind={"journal": False})
        self.assertEqual(shared["sources"]["journal"]["records"][0]["kind"], "observed")
        self.assertEqual(shared["sources"]["index"]["records"][0]["kind"], "candidate")

    def test_validate_only_authorized_flags_before_scan(self):
        for flags in ([], {"journal": 1}, {"index": None}, {"index": "true"}):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.query(None, include_kind=True, source_include_kind=flags)
        result = self.query(self.rows(), source_grants={"index": True},
                            source_include_kind={"journal": 1, "index": True})
        self.assertEqual(list(result["sources"]), ["index"])
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(result["sources"]["index"]["records"][0]["kind"], "unknown")
        self.assertEqual(self.query(None, source_grants={}, source_include_kind=[]),
                         {"status": "authorization-restricted", "records": []})
