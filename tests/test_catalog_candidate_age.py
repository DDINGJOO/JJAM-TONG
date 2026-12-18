from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateAge(unittest.TestCase):
    first = MappingProposal("team", "qa", "relay", "blue", "sink",
                            ("east", "bucket", "old"), "sync", 0, 20, 5)
    second = replace(first, resource=("east", "bucket", "new"), collected_at=8)

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="team", environment="qa",
                                        service="relay", deployment="blue",
                                        valid_at=7, known_at=10, **options)

    def test_slot_refresh_does_not_refresh_each_candidate(self):
        rows = (self.first, self.second, replace(self.first, source="audit"),
                replace(self.second, source="audit", collected_at=10),
                replace(self.second, collected_at=3))
        result = self.read(*rows, candidate_max_age=2, source_max_age=2)
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["incomplete"])
        slot = result["slots"]["sink"]
        self.assertEqual(slot["stale_sources"], [])
        self.assertEqual({c["resource"]: c["stale_sources"] for c in slot["candidates"]},
                         {self.first.resource: ["audit", "sync"], self.second.resource: []})
        default = self.read(*rows)
        self.assertFalse(default["incomplete"])
        self.assertNotIn("stale_sources", default["slots"]["sink"]["candidates"][0])

    def test_restricted_and_future_rows_do_not_contribute(self):
        result = self.read(self.first, replace(self.second, source="hidden"),
                           replace(self.first, collected_at=11), candidate_max_age=0,
                           asset_grants={("team", "qa", self.first.resource)})
        self.assertEqual((result["status"], result["reason"]), ("partial", "restricted"))
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["slots"]["sink"]["candidates"], [
            dict(resource=self.first.resource, proposals=(self.first,), stale_sources=["sync"])])

    def test_boundary_and_missing_evidence(self):
        fresh = self.read(self.second, candidate_max_age=2)
        self.assertFalse(fresh["incomplete"])
        missing = self.read(self.second, candidate_max_age=2, expected_sources={"audit"})
        self.assertTrue(missing["incomplete"])
        self.assertEqual(missing["slots"]["sink"]["missing_sources"], ["audit"])
        self.assertEqual(self.read(candidate_max_age=0), self.read())
        for age in (-1, True, 0.5, "2"):
            with self.assertRaises(ValueError):
                self.read(candidate_max_age=age)
