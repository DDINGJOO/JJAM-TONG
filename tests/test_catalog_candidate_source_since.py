"""Independent collection windows for mapping proposals."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class SourceWindowTest(unittest.TestCase):
    row = MappingProposal("org", "east", "queue", "blue", "disk",
                          ("zone", "volume", "a"), "inventory", 1, 5, 8)
    other = replace(row, resource=("zone", "volume", "b"))
    bounds = {"inventory": 8, "scan": 3}

    def read(self, *rows, bounds=bounds, **options):
        return query_mapping_candidates(
            rows, organization="org", environment="east", service="queue",
            deployment="blue", valid_at=2, known_at=10, summarize_sources=True,
            report_source_conflicts=True, proposal_source_since=bounds, **options)

    def test_intersection_and_unlisted_source(self):
        scan = replace(self.row, source="scan")
        extra = replace(self.row, source="audit", collected_at=7)
        rows = (self.row, scan, extra, replace(scan, collected_at=6),
                replace(extra, collected_at=6), replace(self.row, collected_at=11))
        result = self.read(*rows, collected_since=6)
        self.assertEqual(result, self.read(scan, extra, bounds=None))
        self.assertEqual(result["slots"]["disk"]["candidates"][0]["latest_by_source"],
                         {"scan": 8, "audit": 7})
        self.assertEqual(self.read(*rows, proposal_pairs={("disk", "inventory")})["status"],
                         "unknown")

    def test_conflicts_use_visible_proposals_only(self):
        latest = replace(self.row, collected_at=10)
        self.assertEqual(self.read(latest, self.other), self.read(latest, bounds=None))
        result = self.read(latest, replace(self.other, collected_at=9))
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["slots"]["disk"]["conflicting_sources"], ["inventory"])

    def test_missing_and_restricted(self):
        for row in (replace(self.row, source=None), replace(self.row, collected_at=None)):
            self.assertEqual(self.read(row), dict(status="partial", incomplete=True, slots={}))
        self.assertEqual(self.read(self.other, asset_grants=set()),
                         dict(status="restricted", reason="restricted", incomplete=False, slots={}))

    def test_bad_bounds(self):
        for bounds in ([], {" ": 3}, {1: 2}, {"a": True}, {"a": 10}, {"b": 11}, {"c": 2.5}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                self.read(bounds=bounds)
