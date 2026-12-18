from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class ExclusiveThreshold(unittest.TestCase):
    first = MappingProposal("org", "dev", "mail", "east", "cache",
                            ("region", "node", "a"), "inventory", 1, 20, 3)
    second = replace(first, resource=("region", "node", "b"))

    def read(self, *rows, minimum=1, **options):
        return query_mapping_candidates(
            rows, organization="org", environment="dev", service="mail", deployment="east",
            valid_at=4, known_at=6, candidate_min_exclusive_sources=minimum, **options)

    def test_shared_and_disjoint_support_with_equal_totals(self):
        rows = (self.first, replace(self.first, collected_at=5),
                replace(self.first, source="scan"), replace(self.second, source="watch"))
        shared = self.read(*rows, self.second, minimum=2, candidate_min_sources=2,
                           report_candidate_support=True)
        self.assertEqual((shared["status"], shared["incomplete"]), ("conflict", True))
        for item in shared["slots"]["cache"]["candidates"]:
            self.assertEqual((item["source_count"], item["exclusive_source_count"]), (2, 1))
            self.assertEqual(item["shared_sources"], ["inventory"])
        separate = self.read(*rows, replace(self.second, source="audit"), minimum=2)
        self.assertEqual((separate["status"], separate["incomplete"]), ("conflict", False))
        self.assertFalse(self.read(*rows, self.second)["incomplete"])
        self.assertTrue(self.read(self.first, self.second, rows[2])["incomplete"])

    def test_only_visible_proposals_in_same_slot_compete(self):
        result = self.read(self.first, replace(self.second, slot="queue"),
                           replace(self.second, collected_at=6),
                           proposal_source_until={"inventory": 5})
        self.assertFalse(result["incomplete"])
        for slot in ("cache", "queue"):
            self.assertEqual(result["slots"][slot]["candidates"][0]["exclusive_source_count"], 1)
        limited = self.read(self.first, self.second, asset_grants={("org", "dev", self.first.resource)})
        self.assertEqual(limited["reason"], "restricted")
        self.assertEqual(limited["slots"]["cache"]["candidates"], [
            dict(resource=self.first.resource, proposals=(self.first,), exclusive_source_count=1)])

    def test_empty_default_and_missing(self):
        self.assertEqual(self.read()["status"], "unknown")
        self.assertEqual(self.read(self.first, minimum=2)["status"], "partial")
        self.assertTrue(self.read(self.first, replace(self.second, source=""))["incomplete"])
        self.assertNotIn("exclusive_source_count",
                         self.read(self.first, minimum=None)["slots"]["cache"]["candidates"][0])

    def test_invalid_threshold(self):
        for value in (True, False, 0, -1, 1.5, "2"):
            with self.assertRaises(ValueError):
                self.read(minimum=value)
