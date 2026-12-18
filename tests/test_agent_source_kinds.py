"""Synthetic per-source evidence selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceKindsTest(unittest.TestCase):
    scope = Scope("lab", "east", "pump", "b5", 9)
    coverage = {"ledger": "complete", "cache": "complete"}
    row = dict(scope=scope, source="ledger", originalRef="ref/1", version="5", collectedAt=9)

    def query(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=self.coverage, **options)

    def test_each_kind_filters_before_limit_and_unknown_stays_local(self):
        rows = [dict(self.row, source=source, kind=kind, originalRef=kind)
                for source in self.coverage for kind in ("hypothesis", "candidate", "observed")]
        rows.append(self.row)
        kinds = {"ledger": "observed", "cache": "candidate"}
        sources = self.query(rows, source_kinds=kinds, limit=1)["sources"]
        for source, kind in kinds.items():
            records = sources[source]["records"]
            self.assertEqual([r["originalRef"] for r in records], [kind])
            self.assertNotIn("kind", records[0])
        self.assertEqual(sources["ledger"]["status"], "partial")
        self.assertEqual(sources["ledger"]["gaps"], ["kind-unknown"])
        self.assertEqual(sources["cache"]["status"], "complete")

    def test_only_authorized_sources_require_kinds(self):
        result = self.query([dict(self.row, kind="hypothesis")], source_grants={"ledger": True},
                            source_kinds={"ledger": "hypothesis"}, include_kind=True)
        self.assertEqual(list(result["sources"]), ["ledger"])
        self.assertEqual(result["sources"]["ledger"]["records"][0]["kind"], "hypothesis")
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.query(None, source_grants={}, source_kinds=[])["status"],
                         "authorization-restricted")

    def test_invalid_filters_rejected_before_scan(self):
        for kinds in ([], {"ledger": "observed"}, {"ledger": None, "cache": "candidate"},
                      {"ledger": "unknown", "cache": "candidate"}):
            with self.subTest(kinds=kinds), self.assertRaises(ValueError):
                self.query(None, source_kinds=kinds)
        with self.assertRaises(ValueError):
            self.query(None, source_kinds=dict.fromkeys(self.coverage, "observed"),
                       expected_kind="observed")

    def test_default_still_returns_untyped_rows(self):
        ledger = self.query([self.row])["sources"]["ledger"]
        self.assertEqual(ledger["status"], "complete")
        self.assertEqual(ledger["records"][0]["originalRef"], "ref/1")
