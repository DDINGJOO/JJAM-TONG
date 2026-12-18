"""Exact exclusions for evidence kinds sharing an origin (#14)."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentExcludedKindVersionRefsTest(unittest.TestCase):
    scope = Scope("delta", "lab", "queue", "b3", 8)
    row = dict(scope=scope, source="live", kind="observed", version="v1",
               originalRef="R", collectedAt=7)
    excluded = {"live": frozenset({("observed", "v1", "R"), ("candidate", "v2", "S")})}

    def read(self, rows, excluded=excluded, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"live": "complete", "copy": "complete"},
                                   source_excluded_kind_version_refs=excluded, **options)

    def test_only_exact_triples_removed_before_order_and_limit(self):
        for change in (dict(kind="candidate"), dict(version="v2"), dict(originalRef="S")):
            kept = dict(self.row, collectedAt=4, **change)
            result = self.read([self.row, kept, dict(self.row, source="copy")],
                               limit=1, newest_first=True, include_kind=True)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["sources"]["live"]["records"],
                             [{k: v for k, v in kept.items() if k != "scope"}])
            self.assertEqual(result["sources"]["copy"]["records"][0]["kind"], "observed")

    def test_combines_with_existing_filters_without_kind_output(self):
        rows = [self.row, dict(self.row, originalRef="S"), dict(self.row, kind="hypothesis")]
        result = self.read(rows, source_excluded_version_refs={"live": {("v1", "S")}},
                           expected_kind="observed")
        self.assertEqual(result["status"], "no-data")
        self.assertEqual(self.read([self.row], {})["status"], "complete")
        self.assertEqual(self.read([self.row])["status"], "no-data")

    def test_missing_kind_is_partial_without_exposing_kind_by_default(self):
        missing = dict(self.row)
        del missing["kind"]
        result = self.read([missing, dict(self.row, kind="candidate")])
        live = result["sources"]["live"]
        self.assertEqual(live["status"], "partial")
        self.assertEqual(live["gaps"], ["kind-unknown"])
        self.assertEqual(len(live["records"]), 1)
        self.assertNotIn("kind", live["records"][0])

    def test_missing_fields_and_denied_sources(self):
        for field in ("source", "version", "originalRef", "kind"):
            result = self.read([dict(self.row, **{field: []})], dict(self.excluded, copy=[]),
                               source_grants={"live": True}, include_kind=True)
            self.assertEqual(result["gaps"], ["authorization-restricted"])
            self.assertEqual(list(result["sources"]), ["live"])
            self.assertEqual(result["sources"]["live"]["gaps"],
                             ["kind-unknown" if field == "kind" else "missing-origin"])
        self.assertEqual(self.read(None, [], source_grants={})["status"], "authorization-restricted")

    def test_invalid_exclusions_fail_before_scan(self):
        for excluded in ([], {"live": set()}, {"live": [("observed", "v1", "R")]},
                         {"live": {("observed", "v1")}}, {"live": {("unknown", "v1", "R")}},
                         {"live": {("observed", " ", "R")}}, {"live": {("observed", "v1", 1)}}):
            with self.subTest(excluded=excluded), self.assertRaises(ValueError):
                self.read(None, excluded)
