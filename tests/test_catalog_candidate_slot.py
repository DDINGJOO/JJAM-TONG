"""Single-slot mapping evidence for BDD-CAT-003, 004 and 006."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateSlotTest(unittest.TestCase):
    def setUp(self):
        self.row = MappingProposal("lab", "north", "relay", "canary", "cache",
                                   ("zone-a", "node", "4"), "inventory", 1, 8, 4)
        self.other = replace(self.row, resource=("zone-b", "node", "4"), source="scan")

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="lab", environment="north",
                                        service="relay", deployment="canary",
                                        valid_at=5, known_at=6, **options)

    def test_scope_before_conflict_and_provenance(self):
        mirror = replace(self.row, source="audit")
        queue = replace(self.row, slot="queue")
        rows = (self.row, queue, self.other, mirror, replace(self.other, slot="queue"))
        self.assertEqual(set(self.read(*rows)["slots"]), {"cache", "queue"})
        result = self.read(*rows, expected_slot="cache")
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(list(result["slots"]), ["cache"])
        self.assertEqual(result["slots"]["cache"]["candidates"], [
            dict(resource=self.row.resource, proposals=(self.row, mirror)),
            dict(resource=self.other.resource, proposals=(self.other,))])
        single = self.read(self.row, queue, rows[-1], expected_slot="cache")
        self.assertEqual(single["status"], "candidate")
        self.assertEqual(self.read(*rows, expected_slot="Cache")["status"], "unknown")

    def test_incomplete_and_invalid(self):
        result = self.read(self.row, replace(self.other, slot=None), expected_slot="cache")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["status"], "partial")
        for invalid in (None, " ", 3, False):
            with self.assertRaises(ValueError):
                self.read(expected_slot=invalid)

    def test_grants_precede_slot_selection(self):
        grants = {("lab", "north", self.row.resource)}
        visible = self.read(self.row, expected_slot="cache")
        for slot in ("cache", "queue", ""):
            hidden = replace(self.other, slot=slot)
            result = self.read(self.row, hidden, expected_slot="cache", asset_grants=grants)
            self.assertEqual(result, dict(visible, status="partial", reason="restricted"))
            self.assertEqual(self.read(hidden, expected_slot="cache",
                                       asset_grants=set())["status"], "restricted")
