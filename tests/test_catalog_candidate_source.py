"""Source provenance for BDD-CAT-003, 004 and 006."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateSourceTest(unittest.TestCase):
    def setUp(self):
        self.row = MappingProposal("lab", "east", "relay", "blue", "cache",
                                   ("a", "node", "7"), "scan", 1, 9, 3)
        self.peer = replace(self.row, resource=("b", "node", "7"), source="other")

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="lab", environment="east",
                                        service="relay", deployment="blue",
                                        valid_at=4, known_at=6, **options)

    def test_repeated_proposals_keep_original_order_and_visible_maximum(self):
        rows = (self.row, replace(self.row, collected_at=6), self.row,
                replace(self.row, source="audit", collected_at=5))
        for visible in (rows, rows[::-1]):
            inputs = visible + (replace(self.row, collected_at=7),
                                replace(self.row, valid_until=4, source="expired"))
            default = self.read(*inputs)
            self.assertEqual(default["slots"]["cache"]["candidates"],
                             [dict(resource=self.row.resource, proposals=visible)])
            result = self.read(*inputs, summarize_sources=True)
            candidate = result["slots"]["cache"]["candidates"][0]
            self.assertEqual(candidate.pop("latest_by_source"), {"scan": 6, "audit": 5})
            self.assertEqual(result, default)

    def test_independent_resources_and_slots(self):
        queue = replace(self.row, slot="queue", collected_at=5)
        result = self.read(self.row, self.peer, queue, summarize_sources=True)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual([c["latest_by_source"] for c in result["slots"]["cache"]["candidates"]],
                         [{"scan": 3}, {"other": 3}])
        self.assertEqual(result["slots"]["queue"]["candidates"][0]["latest_by_source"],
                         {"scan": 5})

    def test_hidden_and_incomplete(self):
        allowed = {("lab", "east", self.row.resource)}
        result = self.read(self.row, self.peer, asset_grants=allowed, summarize_sources=True)
        self.assertEqual(result, dict(self.read(self.row, summarize_sources=True),
                                      status="partial", reason="restricted"))
        self.assertEqual(self.read(self.peer, asset_grants=allowed,
                                   summarize_sources=True)["status"], "restricted")
        for row in (replace(self.row, source=" "), replace(self.row, collected_at=None)):
            self.assertEqual(self.read(row, summarize_sources=True),
                             dict(status="partial", incomplete=True, slots={}))
        self.assertEqual(self.read(summarize_sources=True)["status"], "unknown")
        with self.assertRaises(ValueError):
            self.read(self.row, summarize_sources=1)
