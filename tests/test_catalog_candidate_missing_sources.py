from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateSources(unittest.TestCase):
    one = MappingProposal("org", "dev", "maps", "green", "cache",
                          ("west", "store", "a"), "inventory", 0, 20, 4)
    two = replace(one, resource=("west", "store", "b"), source="scan")
    required = frozenset({"scan", "inventory"})

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="org", environment="dev",
                                        service="maps", deployment="green",
                                        valid_at=5, known_at=6, **options)

    def test_complete_slot_with_split_support(self):
        result = self.read(self.one, self.two, expected_sources=self.required,
                           candidate_expected_sources=self.required)
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["incomplete"])
        slot = result["slots"]["cache"]
        self.assertEqual(slot["missing_sources"], [])
        self.assertEqual({c["resource"]: c["missing_sources"] for c in slot["candidates"]},
                         {self.one.resource: ["scan"], self.two.resource: ["inventory"]})

    def test_complete_and_default(self):
        result = self.read(self.one, replace(self.one, source="scan"),
                           candidate_expected_sources=self.required)
        self.assertFalse(result["incomplete"])
        self.assertEqual(result["slots"]["cache"]["candidates"][0]["missing_sources"], [])
        self.assertNotIn("missing_sources", self.read(self.one)["slots"]["cache"]["candidates"][0])

    def test_visible_evidence_only(self):
        result = self.read(self.one, self.two, replace(self.one, source="scan", collected_at=7),
                           asset_grants={("org", "dev", self.one.resource)},
                           candidate_expected_sources={"scan", "audit"})
        self.assertEqual((result["status"], result["reason"]), ("partial", "restricted"))
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["slots"]["cache"]["candidates"], [
            dict(resource=self.one.resource, proposals=(self.one,), missing_sources=["audit", "scan"])])

    def test_empty_and_invalid(self):
        self.assertEqual(self.read(candidate_expected_sources=self.required), self.read())
        for invalid in (None, set(), ["a"], {" "}, {2}):
            with self.assertRaises(ValueError):
                self.read(candidate_expected_sources=invalid)
