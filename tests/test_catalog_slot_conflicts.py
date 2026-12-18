"""Distinguish disagreement across sources from conflicts within a source."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class SlotConflictTest(unittest.TestCase):
    def setUp(self):
        self.base = MappingProposal("org", "east", "router", "blue", "store",
                                    ("account-a", "volume", "7"), "scan", 1, 9, 4)
        self.second = replace(self.base, resource=("account-b", "volume", "7"))

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="org", environment="east",
                                        service="router", deployment="blue",
                                        valid_at=5, known_at=6, **options)

    def test_multiple_sources_and_slots(self):
        a, b = self.base, self.second
        rows = (a, replace(a, collected_at=6), replace(b, source="audit"),
                replace(b, slot="backup"))
        result = self.read(*rows, report_source_conflicts=True)
        self.assertEqual(result["status"], "conflict")
        for slot in result["slots"].values():
            self.assertEqual(slot["conflicting_sources"], [])
        rows += (b, replace(a, source="audit"))
        result = self.read(*rows, report_source_conflicts=True, summarize_sources=True)
        self.assertEqual(result["slots"]["store"].pop("conflicting_sources"), ["audit", "scan"])
        self.assertEqual(result["slots"]["backup"].pop("conflicting_sources"), [])
        self.assertEqual(result, self.read(*rows, summarize_sources=True))

    def test_visibility_and_incomplete_proposals(self):
        a, b = self.base, self.second
        result = self.read(a, replace(b, collected_at=7), replace(b, valid_until=5),
                           replace(b, source=" "), replace(b, slot=None),
                           replace(b, deployment="green"), report_source_conflicts=True)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["slots"]["store"]["conflicting_sources"], [])
        limited = self.read(a, b, asset_grants={("org", "east", a.resource)},
                            report_source_conflicts=True)
        self.assertEqual(limited["reason"], "restricted")
        self.assertEqual(limited["slots"], self.read(a, report_source_conflicts=True)["slots"])
        self.assertEqual(self.read(b, asset_grants=set(), report_source_conflicts=True)["slots"], {})

    def test_missing_and_invalid(self):
        self.assertEqual(self.read(report_source_conflicts=True)["status"], "unknown")
        with self.assertRaises(ValueError):
            self.read(self.base, report_source_conflicts=1)


if __name__ == "__main__":
    unittest.main()
