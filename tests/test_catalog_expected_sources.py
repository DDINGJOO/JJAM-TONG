from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class ExpectedSources(unittest.TestCase):
    first = MappingProposal("lab", "east", "worker", "blue", "primary",
                            ("site", "volume", "a"), "scan", 1, 12, 5)
    second = replace(first, source="sync")
    other = replace(first, source="audit", resource=("site", "volume", "b"))

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="lab", environment="east",
                                        service="worker", deployment="blue",
                                        valid_at=6, known_at=9, **options)

    def test_agreement_and_independent_slots(self):
        rows = [self.first, self.second, replace(self.other, slot="backup")]
        result = self.read(*rows, expected_sources=frozenset({"sync", "scan", "audit"}),
                           report_latest_common=True)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["incomplete"])
        primary = result["slots"]["primary"]
        self.assertEqual(primary["latest_common"], [self.first.resource])
        self.assertEqual(primary["missing_sources"], ["audit"])
        self.assertEqual(result["slots"]["backup"]["missing_sources"], ["scan", "sync"])
        complete = self.read(*rows[:2], expected_sources={"scan"})
        self.assertEqual(complete["slots"]["primary"].pop("missing_sources"), [])
        self.assertEqual(complete, self.read(*rows[:2]))

    def test_filtered_and_hidden(self):
        expected = {"scan", "audit"}
        for row, filters in [(replace(self.other, collected_at=10), {}),
                             (replace(self.other, valid_until=6), {}),
                             (self.other, {"proposal_sources": {"scan"}})]:
            result = self.read(self.first, row, expected_sources=expected, **filters)
            self.assertEqual(result, self.read(self.first, expected_sources=expected))
        grants = {("lab", "east", self.first.resource)}
        result = self.read(self.first, self.other, expected_sources=expected, asset_grants=grants)
        self.assertEqual(result["reason"], "restricted")
        self.assertEqual(result["slots"], self.read(self.first, expected_sources=expected)["slots"])
        hidden = self.read(self.other, expected_sources=expected, asset_grants=grants)
        self.assertEqual((hidden["status"], hidden["slots"]), ("restricted", {}))

    def test_conflict_empty_and_invalid(self):
        result = self.read(self.first, self.other, expected_sources={"sync"})
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["incomplete"])
        self.assertEqual(self.read(expected_sources={"sync"}), self.read())
        for invalid in (set(), None, "scan", ["scan"], {" "}, {1}):
            with self.assertRaises(ValueError):
                self.read(expected_sources=invalid)
