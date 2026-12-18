"""Synthetic evidence kinds at one authorized point for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence, query_agent_sources


class AgentKindTest(unittest.TestCase):
    scope = Scope("atelier", "east", "render", "b5", 7)
    row = dict(scope=scope, source="trace", originalRef="r/1", version="5", collectedAt=8)

    def read(self, rows, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", **options)

    def test_explicit_kinds_only_when_requested(self):
        kinds = ["candidate", "observed", "hypothesis"]
        rows = [dict(self.row, kind=kind) for kind in kinds]
        default = self.read(rows + [self.row])
        self.assertEqual(default["status"], "complete")
        self.assertTrue(all("kind" not in row for row in default["records"]))
        result = self.read(rows, include_kind=True)
        self.assertEqual(result["status"], "complete")
        self.assertEqual([row["kind"] for row in result["records"]], kinds)

    def test_missing_and_invalid_are_unknown_even_for_trace(self):
        rows = [self.row, dict(self.row, kind="Observed"), dict(self.row, kind=[])]
        result = self.read(rows, include_kind=True)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["kind-unknown"])
        self.assertEqual([row["kind"] for row in result["records"]], ["unknown"] * 3)

    def test_grouped_limit_keeps_late_gap_local_to_source(self):
        rows = [dict(self.row, kind="observed"), self.row,
                dict(self.row, source="index", kind="candidate")]
        result = query_agent_sources(rows, {self.scope: True}, self.scope, limit=1,
                                     source_coverage={"trace": "complete", "index": "complete"},
                                     include_kind=True)
        self.assertEqual(result["status"], "truncated")
        trace = result["sources"]["trace"]
        self.assertEqual([row["kind"] for row in trace["records"]], ["observed"])
        self.assertEqual(trace["gaps"], ["kind-unknown"])
        self.assertEqual(result["sources"]["index"]["status"], "complete")
        self.assertEqual(result["sources"]["index"]["records"][0]["kind"], "candidate")

    def test_restricted_reads_do_not_scan(self):
        denied = {"status": "authorization-restricted", "records": []}
        self.assertEqual(query_agent_evidence(None, {}, self.scope, include_kind=True), denied)
        self.assertEqual(query_agent_sources(None, {}, self.scope, source_coverage={},
                                             include_kind=True), denied)
