"""Check sole proposals at each source's last visible collection."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestExclusive(unittest.TestCase):
    a = MappingProposal("lab", "qa", "reports", "east", "cache",
                        ("rack", "node", "a"), "scan", 0, 20, 2)
    b = replace(a, resource=("rack", "node", "b"), collected_at=6)

    def query(self, rows, enabled=True, **options):
        return query_mapping_candidates(
            rows, organization="lab", environment="qa", service="reports",
            deployment="east", valid_at=5, known_at=8,
            report_latest_exclusive=enabled, **options)

    def test_conflict_resolved_by_one_source_but_tied_for_another(self):
        rows = [self.a, replace(self.b, collected_at=2), self.b, self.b,
                replace(self.b, source="audit", collected_at=4),
                replace(self.a, source="dual", collected_at=6),
                replace(self.b, source="dual"), replace(self.a, collected_at=9)]
        for order in (rows, rows[::-1]):
            result = self.query(order, report_latest_support=True)
            self.assertEqual(result["status"], "conflict")
            candidates = result["slots"]["cache"]["candidates"]
            self.assertEqual({c["resource"]: c.pop("latest_exclusive_sources")
                              for c in candidates},
                             {self.a.resource: [], self.b.resource: ["audit", "scan"]})
            self.assertEqual(result, self.query(order, False, report_latest_support=True))

    def test_slot_and_visibility_boundaries(self):
        rows = [self.a, replace(self.b, slot="backup")]
        visible = self.query(rows)["slots"]
        for slot in ("cache", "backup"):
            candidate = visible[slot]["candidates"][0]
            self.assertEqual(candidate["latest_exclusive_sources"], ["scan"])
            self.assertNotIn("latest_sources", candidate)
        limited = self.query([self.a, self.b], asset_grants={("lab", "qa", self.a.resource)})
        self.assertEqual(limited["reason"], "restricted")
        self.assertEqual(limited["slots"], {"cache": visible["cache"]})

    def test_missing_and_invalid(self):
        self.assertEqual(self.query([])["status"], "unknown")
        self.assertEqual(self.query([replace(self.a, collected_at=None)])["status"], "partial")
        with self.assertRaises(ValueError):
            self.query([], 1)
