from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestThreshold(unittest.TestCase):
    old = MappingProposal("team", "qa", "map", "blue", "store",
                          ("site", "disk", "a"), "scan", 1, 20, 2)
    new = replace(old, resource=("site", "disk", "b"), collected_at=5)

    def read(self, *rows, minimum=1, **options):
        return query_mapping_candidates(
            rows, organization="team", environment="qa", service="map", deployment="blue",
            valid_at=4, known_at=7, candidate_min_latest_sources=minimum, **options)

    def test_superseded_proposal_stays_visible_without_support(self):
        for rows in [(self.old, self.new), (self.new, self.old)]:
            result = self.read(*rows)
            self.assertEqual((result["status"], result["incomplete"]), ("conflict", True))
            candidates = result["slots"]["store"]["candidates"]
            self.assertCountEqual(candidates, [
                dict(resource=row.resource, proposals=(row,), latest_source_count=count)
                for row, count in [(self.old, 0), (self.new, 1)]])

    def test_duplicate_ties_count_once_per_source_and_asset(self):
        tie = replace(self.old, collected_at=5)
        rows = (tie, tie, self.new, replace(self.old, source="audit"))
        self.assertTrue(self.read(*rows, minimum=2)["incomplete"])
        result = self.read(*rows, replace(self.new, source="sync"), minimum=2,
                           report_latest_support=True)
        self.assertFalse(result["incomplete"])
        for item in result["slots"]["store"]["candidates"]:
            self.assertEqual(item["latest_source_count"], 2)
            self.assertEqual(len(item["latest_sources"]), 2)

    def test_scope_and_visibility_before_counting(self):
        visible = self.read(self.old)
        hidden = self.read(self.old, self.new, asset_grants={("team", "qa", self.old.resource)})
        self.assertEqual(hidden["reason"], "restricted")
        self.assertEqual(hidden["slots"], visible["slots"])
        self.assertEqual(self.read(self.old, self.new, proposal_source_until={"scan": 4}), visible)
        self.assertFalse(self.read(self.old, replace(self.new, slot="backup"),
                                   replace(self.new, collected_at=8))["incomplete"])

    def test_missing_empty_default_and_invalid(self):
        self.assertEqual(self.read()["status"], "unknown")
        self.assertEqual(self.read(self.old, minimum=2)["status"], "partial")
        self.assertTrue(self.read(self.old, replace(self.new, collected_at=None))["incomplete"])
        default = self.read(self.old, minimum=None, report_latest_support=True)
        self.assertNotIn("latest_source_count", default["slots"]["store"]["candidates"][0])
        for value in (True, False, 0, -1, 1.2, "1"):
            with self.assertRaises(ValueError):
                self.read(minimum=value)
