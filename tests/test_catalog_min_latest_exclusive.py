from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestExclusiveMinimum(unittest.TestCase):
    old = MappingProposal("org", "qa", "notes", "green", "data",
                          ("site", "disk", "left"), "scan", 0, 20, 2)
    new = replace(old, resource=("site", "disk", "right"), collected_at=6)

    def lookup(self, *rows, minimum=1, **options):
        return query_mapping_candidates(
            rows, organization="org", environment="qa", service="notes", deployment="green",
            valid_at=4, known_at=8, candidate_min_latest_exclusive_sources=minimum, **options)

    def test_resolved_tie_and_current_tie(self):
        rows = (self.old, replace(self.new, collected_at=2), self.new, self.new,
                replace(self.old, source="audit"))
        for ordered in (rows, rows[::-1]):
            result = self.lookup(*ordered)
            self.assertEqual((result["status"], result["incomplete"]), ("conflict", False))
            for item in result["slots"]["data"]["candidates"]:
                self.assertEqual(item["latest_exclusive_source_count"], 1)
                self.assertNotIn("latest_exclusive_sources", item)
        tied = self.lookup(*rows, replace(self.old, collected_at=6),
                           candidate_min_latest_sources=1, report_latest_exclusive=True)
        self.assertEqual((tied["status"], tied["incomplete"]), ("conflict", True))
        left, right = tied["slots"]["data"]["candidates"]
        self.assertEqual(left["latest_exclusive_sources"], ["audit"])
        self.assertEqual(right["latest_source_count"], 1)
        self.assertEqual(right["latest_exclusive_source_count"], 0)

    def test_visible_per_slot_and_time(self):
        base = self.lookup(self.old)
        limited = self.lookup(self.old, self.new, asset_grants={("org", "qa", self.old.resource)})
        self.assertEqual(limited["reason"], "restricted")
        self.assertEqual(limited["slots"], base["slots"])
        self.assertEqual(self.lookup(self.old, replace(self.new, collected_at=9)), base)
        self.assertFalse(self.lookup(self.old, replace(self.new, slot="logs"))["incomplete"])

    def test_threshold_and_default(self):
        self.assertEqual(self.lookup(self.old, self.old, minimum=2)["status"], "partial")
        self.assertEqual(self.lookup(self.old, replace(self.old, source="feed"),
                                     minimum=2)["status"], "candidate")
        default = self.lookup(self.old, minimum=None, report_latest_exclusive=True)
        self.assertNotIn("latest_exclusive_source_count", default["slots"]["data"]["candidates"][0])

    def test_missing_empty_invalid(self):
        self.assertEqual(self.lookup()["status"], "unknown")
        self.assertEqual(self.lookup(replace(self.old, collected_at=None))["status"], "partial")
        for invalid in (True, 0, -1, 1.5, "2"):
            with self.assertRaises(ValueError):
                self.lookup(minimum=invalid)
