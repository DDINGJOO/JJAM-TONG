"""Collection windows for resource proposals, independent of validity."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateWindowTest(unittest.TestCase):
    row = MappingProposal("lab", "west", "sync", "canary", "store",
                          ("region-a", "vm", "9"), "import", 1, 5, 8)
    peer = replace(row, resource=("region-b", "vm", "9"), collected_at=6)

    def read(self, *rows, **options):
        return query_mapping_candidates(
            rows, organization="lab", environment="west", service="sync",
            deployment="canary", valid_at=4, known_at=8, summarize_sources=True,
            report_source_conflicts=True, **options)

    def test_window_precedes_aggregation(self):
        rows = (self.peer, replace(self.row, collected_at=5, source="old"), self.row,
                replace(self.peer, collected_at=9), replace(self.peer, collected_at=7, valid_until=4))
        full = self.read(*rows)
        self.assertEqual(full["status"], "conflict")
        self.assertEqual(full["slots"]["store"]["conflicting_sources"], ["import"])
        self.assertEqual(self.read(*rows, collected_since=5)["status"], "conflict")
        recent = self.read(*rows, collected_since=6)
        self.assertEqual(recent, self.read(self.row))
        self.assertEqual(recent["slots"]["store"], dict(
            status="candidate", conflicting_sources=[], candidates=[
                dict(resource=self.row.resource, proposals=(self.row,), latest_by_source={"import": 8})]))

    def test_unknown_time_and_grants(self):
        grants = {("lab", "west", self.row.resource)}
        self.assertEqual(self.read(self.peer, collected_since=6, asset_grants=grants)["status"],
                         "unknown")
        missing = replace(self.row, collected_at=None)
        self.assertEqual(self.read(missing, collected_since=6),
                         dict(status="partial", incomplete=True, slots={}))
        result = self.read(self.row, self.peer, collected_since=5, asset_grants=grants)
        self.assertEqual(result, dict(self.read(self.row), status="partial", reason="restricted"))

    def test_invalid_window(self):
        for lower in (True, "5", 6.5, 8, 9):
            with self.subTest(lower=lower), self.assertRaises(ValueError):
                self.read(collected_since=lower)


if __name__ == "__main__":
    unittest.main()
