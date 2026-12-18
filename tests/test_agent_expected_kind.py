"""Synthetic evidence kind selection for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence, query_agent_sources


class AgentExpectedKindTest(unittest.TestCase):
    scope = Scope("lab", "west", "meter", "build-7", 4)
    grants = {scope: True}
    row = dict(scope=scope, source="archive", originalRef="ref/1", version="7", collectedAt=5)

    def test_only_matches_count_and_projection_remains_optional(self):
        kinds = ("candidate", "observed", "hypothesis")
        rows = [dict(self.row, kind=k, originalRef=str(i)) for i, k in enumerate(kinds)]
        for i, kind in enumerate(kinds):
            result = query_agent_evidence(rows, self.grants, self.scope, coverage="complete",
                                          limit=1, expected_kind=kind)
            self.assertEqual(result["status"], "complete")
            self.assertEqual([r["originalRef"] for r in result["records"]], [str(i)])
            self.assertNotIn("kind", result["records"][0])

    def test_unknown_cannot_confirm_absence(self):
        for row in (self.row, dict(self.row, kind=[])):
            result = query_agent_evidence([row], self.grants, self.scope, coverage="complete",
                                          expected_kind="observed")
            self.assertEqual(result["records"], [])
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["gaps"], ["kind-unknown"])

    def test_source_limit_and_late_gap_are_local(self):
        match = dict(self.row, kind="candidate")
        other = dict(match, source="index")
        rows = [dict(self.row, kind="observed"), match, self.row, other, other]
        result = query_agent_sources(rows, self.grants, self.scope, limit=1,
                                     source_coverage={"archive": "complete", "index": "complete"},
                                     expected_kind="candidate", include_kind=True)
        archive = result["sources"]["archive"]
        self.assertEqual(archive["status"], "partial")
        self.assertEqual(archive["gaps"], ["kind-unknown"])
        self.assertEqual(archive["records"][0]["kind"], "candidate")
        self.assertEqual(result["sources"]["index"]["status"], "truncated")
        self.assertEqual(result["sources"]["index"]["gaps"], [])

    def test_authorization_precedes_validation_and_scan(self):
        denied = {"status": "authorization-restricted", "records": []}
        self.assertEqual(query_agent_evidence(None, {}, self.scope, expected_kind="bad"), denied)
        self.assertEqual(query_agent_sources(None, self.grants, self.scope, source_grants={},
                                             source_coverage={"archive": "complete"},
                                             expected_kind="bad"), denied)
        for kind in ("unknown", "Observed", []):
            with self.assertRaises(ValueError):
                query_agent_evidence([], self.grants, self.scope, expected_kind=kind)
            with self.assertRaises(ValueError):
                query_agent_sources([], self.grants, self.scope, expected_kind=kind,
                                    source_coverage={"archive": "complete"})
