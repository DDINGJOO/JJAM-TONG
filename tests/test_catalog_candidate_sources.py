"""Select proposal sources without changing authorization or confirming links."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateSourcesTest(unittest.TestCase):
    row = MappingProposal("org", "stage", "ledger", "green", "queue",
                          ("a", "topic", "12"), "inventory", 1, 9, 5)
    peer = replace(row, resource=("b", "topic", "12"), source="watch", collected_at=7)

    def read(self, *rows, **options):
        return query_mapping_candidates(
            rows, organization="org", environment="stage", service="ledger",
            deployment="green", valid_at=4, known_at=8, summarize_sources=True,
            report_source_conflicts=True, **options)

    def test_selected_sources_agree_or_conflict(self):
        other = replace(self.row, source="audit", collected_at=8)
        duplicate = replace(self.row, collected_at=6)
        rows = (self.row, other, self.peer, duplicate, replace(self.row, source="watch"))
        self.assertEqual(self.read(*rows)["status"], "conflict")
        result = self.read(*rows, proposal_sources=frozenset({"inventory", "audit"}))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["slots"]["queue"], dict(
            status="candidate", conflicting_sources=[], candidates=[dict(
                resource=self.row.resource, proposals=(self.row, other, duplicate),
                latest_by_source={"inventory": 6, "audit": 8})]))
        conflict = self.read(*rows, proposal_sources={"inventory", "watch"})
        self.assertEqual(conflict["status"], "conflict")
        self.assertEqual(conflict["slots"]["queue"]["conflicting_sources"], ["watch"])

    def test_intersection_and_missing_source(self):
        rows = (self.row, self.peer, replace(self.peer, slot="backup"))
        opts = dict(expected_slot="queue", collected_since=5)
        self.assertEqual(self.read(*rows, proposal_sources={"watch"}, **opts), self.read(self.peer))
        self.assertEqual(self.read(*rows, proposal_sources={"inventory"}, **opts),
                         dict(status="unknown", slots={}, incomplete=False))
        self.assertEqual(self.read(replace(self.peer, source=None), proposal_sources={"audit"}),
                         dict(status="partial", slots={}, incomplete=True))

    def test_hidden_source_cannot_be_probed(self):
        grants = {("org", "stage", self.row.resource)}
        for source in ("watch", "audit"):
            result = self.read(self.row, replace(self.peer, source=source),
                               proposal_sources={"inventory", "watch"}, asset_grants=grants)
            self.assertEqual(result, dict(self.read(self.row), status="partial", reason="restricted"))

    def test_invalid_selection(self):
        for value in (set(), "watch", ["audit"], {"watch", " "}, {1}, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(proposal_sources=value)


if __name__ == "__main__":
    unittest.main()
