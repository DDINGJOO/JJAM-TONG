"""Classify only the sources visible for each resource in a slot."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateSupportTest(unittest.TestCase):
    def setUp(self):
        self.a = MappingProposal("org", "lab", "relay", "blue", "disk",
                                 ("north", "volume", "3"), "scan", 1, 9, 4)
        self.b = replace(self.a, resource=("south", "volume", "3"))

    def read(self, *rows, **options):
        options.setdefault("report_candidate_support", True)
        return query_mapping_candidates(rows, organization="org", environment="lab",
                                        service="relay", deployment="blue",
                                        valid_at=5, known_at=6, **options)

    def test_sources_are_distinct_per_candidate_and_slot(self):
        a, b = self.a, self.b
        c = replace(b, resource=("east", "volume", "1"), source="audit")
        rows = (a, replace(a, collected_at=6), b, c, replace(a, source="audit"),
                replace(a, source="z"), replace(a, source="m"), replace(b, slot="other"))
        options = dict(summarize_sources=True, report_source_conflicts=True)
        result = self.read(*rows, **options)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["slots"]["disk"]["conflicting_sources"], ["audit", "scan"])
        for slot, expected in (("disk", [(["m", "z"], ["audit", "scan"]),
                                         ([], ["scan"]), ([], ["audit"])]),
                               ("other", [(["scan"], [])])):
            candidates = result["slots"][slot]["candidates"]
            self.assertEqual([(r.pop("exclusive_sources"), r.pop("shared_sources"))
                              for r in candidates], expected)
        self.assertEqual(result, self.read(*rows, report_candidate_support=False, **options))

    def test_filtered_and_missing_proposals(self):
        a, b = self.a, self.b
        result = self.read(a, a, replace(b, collected_at=6), replace(b, valid_until=5),
                           replace(b, source=None), proposal_source_until={"scan": 5})
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["incomplete"])
        candidate, = result["slots"]["disk"]["candidates"]
        self.assertEqual(candidate["exclusive_sources"], ["scan"])
        self.assertEqual(candidate["shared_sources"], [])

    def test_restricted_and_empty(self):
        result = self.read(self.a, self.b, asset_grants={("org", "lab", self.a.resource)})
        self.assertEqual((result["status"], result["reason"]), ("partial", "restricted"))
        self.assertEqual(result["slots"], self.read(self.a)["slots"])
        self.assertEqual(self.read(self.a, asset_grants=set())["slots"], {})
        self.assertEqual(self.read()["status"], "unknown")
        for invalid in (1, None, "yes"):
            with self.assertRaises(ValueError):
                self.read(report_candidate_support=invalid)
