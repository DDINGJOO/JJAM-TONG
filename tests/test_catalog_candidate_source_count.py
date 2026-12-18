from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateSourceCount(unittest.TestCase):
    base = MappingProposal("tenant", "qa", "atlas", "blue", "index",
                           ("zone", "disk", "x"), "inventory", 1, 20, 4)
    scan = replace(base, source="scan")
    other = replace(scan, resource=("zone", "disk", "y"))

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="tenant", environment="qa",
                                        service="atlas", deployment="blue",
                                        valid_at=5, known_at=8, **options)

    def test_conflict_and_repeated_reports(self):
        rows = (self.base, replace(self.base, collected_at=6), self.scan, self.other)
        result = self.read(*rows, candidate_min_sources=2, report_candidate_support=True)
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["incomplete"])
        candidates = result["slots"]["index"]["candidates"]
        self.assertEqual({c["resource"]: c["source_count"] for c in candidates},
                         {self.base.resource: 2, self.other.resource: 1})
        self.assertTrue(all(c["shared_sources"] == ["scan"] for c in candidates))
        full = self.read(*rows, replace(self.other, source="audit"), candidate_min_sources=2)
        self.assertEqual((full["status"], full["incomplete"]), ("conflict", False))

    def test_scope_filters_and_grants(self):
        result = self.read(self.base, self.other, self.scan, replace(self.base, source="audit", collected_at=9),
                           replace(self.scan, slot="queue"), proposal_sources={"inventory", "audit"},
                           asset_grants={("tenant", "qa", self.base.resource)}, candidate_min_sources=2)
        self.assertEqual(result["reason"], "restricted")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["slots"]["index"]["candidates"], [
            dict(resource=self.base.resource, proposals=(self.base,), source_count=1)])
        self.assertEqual(self.read(self.base, asset_grants=set(), candidate_min_sources=1)["slots"], {})

    def test_threshold_and_default(self):
        self.assertEqual(self.read(self.base, candidate_min_sources=2)["status"], "partial")
        self.assertEqual(self.read(self.base, candidate_min_sources=1)["status"], "candidate")
        self.assertNotIn("source_count", self.read(self.base)["slots"]["index"]["candidates"][0])
        self.assertEqual(self.read(candidate_min_sources=1), self.read())

    def test_invalid_threshold(self):
        for value in (True, False, 0, -1, 1.5, "2"):
            with self.assertRaises(ValueError):
                self.read(candidate_min_sources=value)
