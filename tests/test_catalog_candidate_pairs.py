"""Select proposal origins independently for each deployment slot."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidatePairsTest(unittest.TestCase):
    main = MappingProposal("org", "test", "billing", "east", "writer",
                           ("region", "db", "1"), "inventory", 1, 10, 4)
    replica = replace(main, slot="reader", resource=("region", "db", "2"), source="scan")
    pairs = frozenset({("writer", "inventory"), ("reader", "scan")})

    def read(self, *rows, proposal_pairs=pairs, **options):
        return query_mapping_candidates(
            rows, organization="org", environment="test", service="billing",
            deployment="east", valid_at=3, known_at=8, summarize_sources=True,
            report_source_conflicts=True, proposal_pairs=proposal_pairs, **options)

    def test_swapped_sources_cannot_create_conflicts(self):
        swapped = (replace(self.main, slot="reader"), replace(self.replica, slot="writer"))
        selected = self.read(self.main, self.replica, *swapped)
        self.assertEqual(selected["status"], "candidate")
        self.assertEqual(set(selected["slots"]), {"reader", "writer"})
        self.assertEqual(selected, self.read(self.main, self.replica))
        self.assertEqual(self.read(*swapped), dict(status="unknown", slots={}, incomplete=False))
        self.assertEqual(self.read(self.main, self.replica, expected_slot="writer",
                                   proposal_sources={"scan"})["status"], "unknown")

    def test_aggregate_only_selected_proposals(self):
        audit = replace(self.main, source="audit", collected_at=6)
        rival = replace(self.replica, slot="writer", source="audit")
        rows = (self.main, audit, rival, replace(rival, source="scan"))
        result = self.read(*rows, proposal_pairs=set(self.pairs) | {("writer", "audit")})
        self.assertEqual(result["status"], "conflict")
        group = result["slots"]["writer"]
        self.assertEqual(group["conflicting_sources"], ["audit"])
        self.assertEqual(group["candidates"][0], dict(
            resource=self.main.resource, proposals=(self.main, audit),
            latest_by_source={"inventory": 4, "audit": 6}))

    def test_missing_and_restricted(self):
        for row in (replace(self.main, slot=None), replace(self.main, source=" ")):
            self.assertEqual(self.read(row), dict(status="partial", slots={}, incomplete=True))
        grants = {("org", "test", self.main.resource)}
        for hidden in (self.replica, replace(self.replica, source="inventory")):
            self.assertEqual(self.read(self.main, hidden, asset_grants=grants),
                             dict(self.read(self.main), status="partial", reason="restricted"))
            self.assertEqual(self.read(hidden, asset_grants=grants)["status"], "restricted")

    def test_invalid_pairs(self):
        for value in (None, set(), list(self.pairs), {"ab"}, {("role",)}, {("a", 1)},
                      {("a", " ")}, {("", "b")}, {("a", "b", "c")}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(proposal_pairs=value)


if __name__ == "__main__":
    unittest.main()
