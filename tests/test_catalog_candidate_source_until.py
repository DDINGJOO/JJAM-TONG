"""Mapping proposals at independently confirmed collection cutoffs."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class SourceCutoffTest(unittest.TestCase):
    row = MappingProposal("acme", "west", "billing", "green", "cache",
                          ("region", "cluster", "a"), "scan", 1, 6, 8)
    alternate = replace(row, resource=("region", "cluster", "b"), collected_at=9)

    def read(self, *rows, **options):
        return query_mapping_candidates(
            rows, organization="acme", environment="west", service="billing",
            deployment="green", valid_at=3, known_at=10, summarize_sources=True,
            report_source_conflicts=True, **options)

    def test_independent_cutoffs_and_common_ceiling(self):
        inventory = replace(self.row, source="inventory")
        audit = replace(self.row, source="audit", collected_at=10)
        rows = (inventory, self.row, audit, replace(self.row, collected_at=9),
                replace(audit, collected_at=11))
        result = self.read(*rows, proposal_source_until={"scan": 8, "inventory": 7})
        self.assertEqual(result, self.read(self.row, audit))
        self.assertEqual(result["slots"]["cache"]["candidates"][0]["latest_by_source"],
                         {"scan": 8, "audit": 10})
        self.assertEqual(self.read(*rows, proposal_source_until={"audit": 12}),
                         self.read(*rows[:-1]))

    def test_conflict_begins_at_inclusive_boundary(self):
        rows = (self.row, self.alternate)
        self.assertEqual(self.read(*rows, proposal_source_until={"scan": 8}),
                         self.read(self.row))
        result = self.read(*rows, proposal_source_until={"scan": 9})
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["slots"]["cache"]["conflicting_sources"], ["scan"])

    def test_empty_intersections(self):
        for lower in ({"collected_since": 8}, {"proposal_source_since": {"scan": 9}}):
            result = self.read(self.row, self.alternate, proposal_source_until={"scan": 8},
                               **lower)
            self.assertEqual(result, dict(status="unknown", incomplete=False, slots={}))

    def test_cutoff_cannot_hide_missing_provenance_or_restriction(self):
        bounds = {"scan": 7}
        for row in (replace(self.row, source=None), replace(self.row, collected_at=None)):
            self.assertEqual(self.read(row, proposal_source_until=bounds),
                             dict(status="partial", incomplete=True, slots={}))
        self.assertEqual(self.read(self.row, proposal_source_until=bounds, asset_grants=set()),
                         dict(status="restricted", reason="restricted", incomplete=False, slots={}))

    def test_invalid_bounds(self):
        for bounds in ([], {" ": 3}, {1: 2}, {"x": True}, {"x": None}, {"x": 1.5}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                self.read(proposal_source_until=bounds)
