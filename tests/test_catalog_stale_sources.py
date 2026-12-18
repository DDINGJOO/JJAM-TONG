from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class StaleSources(unittest.TestCase):
    old = MappingProposal("demo", "west", "jobs", "green", "input",
                          ("region", "queue", "a"), "sync", 1, 20, 4)
    newer = replace(old, resource=("region", "queue", "b"), collected_at=8)

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="demo", environment="west",
                                        service="jobs", deployment="green",
                                        valid_at=9, known_at=10, **options)

    def test_latest_across_candidates_is_local_to_slot(self):
        rows = (self.newer, self.old, replace(self.old, slot="output"),
                replace(self.old, slot="output", source="audit"))
        options = dict(expected_sources={"sync", "backup"}, report_latest_conflicts=True)
        result = self.read(*rows, source_max_age=2, **options)
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["incomplete"])
        slots = result["slots"]
        self.assertEqual(slots["input"].pop("stale_sources"), [])
        self.assertEqual(slots["output"].pop("stale_sources"), ["audit", "sync"])
        self.assertEqual(slots["output"]["missing_sources"], ["backup"])
        self.assertEqual(result, self.read(*rows, **options))

    def test_only_visible_collections_refresh_source(self):
        fresh = replace(self.newer, collected_at=10)
        self.assertFalse(self.read(fresh, source_max_age=0)["incomplete"])
        for options in (dict(asset_grants={("demo", "west", self.old.resource)}),
                        dict(proposal_source_until={"sync": 9})):
            result = self.read(self.old, fresh, source_max_age=2, **options)
            self.assertEqual(result["status"], "partial")
            self.assertTrue(result["incomplete"])
            self.assertEqual(result["slots"]["input"]["stale_sources"], ["sync"])
            if "asset_grants" in options:
                self.assertEqual(result["reason"], "restricted")

    def test_empty_and_invalid(self):
        self.assertEqual(self.read(source_max_age=0), self.read())
        for age in (-1, True, 2.5, "3"):
            with self.assertRaises(ValueError):
                self.read(source_max_age=age)
