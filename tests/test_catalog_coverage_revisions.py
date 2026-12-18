"""Check revision evidence through the service inventory query."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import (
    CatalogSnapshot, RevisedAssetClaim, query_catalog_coverage,
)


class CoverageRevisionTest(unittest.TestCase):
    def setUp(self):
        self.first = RevisedAssetClaim(
            "lab", "west", "render", "a", ("site", "host", "1"), "ops",
            "declared", "registry", 1, 9, 3, "c1", "m1")
        self.second = replace(self.first, service="mix", mapping_revision="m2")
        inventory = (self.first.resource,)
        self.snapshot = CatalogSnapshot(
            "lab", "west", 4, 5, inventory, inventory, ("mix", "render", "idle"))

    def read(self, *claims, valid_at=4, coverage="complete", **options):
        return query_catalog_coverage(
            claims, self.snapshot, organization="lab", environment="west",
            known_at=7, valid_at=valid_at, coverage=coverage, **options)

    def test_shared_resource_allows_independent_service_revisions(self):
        result = self.read(self.first, self.second, require_revisions=True)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["unmapped"], ["idle"])
        self.assertEqual(set(result["links"]), {"mix", "render"})

    def test_uncertainty_suppresses_inventory_conclusions_only_when_requested(self):
        for row, status in (
            (replace(self.second, catalog_revision=" "), "partial"),
            (replace(self.second, mapping_revision=""), "partial"),
            (replace(self.second, source="mirror", mapping_revision="m3"), "conflict"),
        ):
            claims = (self.first, self.second, row)
            self.assertEqual(self.read(*claims)["status"], "complete")
            result = self.read(*claims, require_revisions=True)
            self.assertEqual(result["reason"], "uncertain_links")
            self.assertEqual(result["status"], "partial")
            self.assertNotIn("unmapped", result)
            self.assertNotIn("unregistered", result)
            for assets in result["links"].values():
                self.assertEqual(assets[0]["status"], status)
                self.assertIsNone(assets[0]["owner"])

    def test_outage_freezes_revision_validation_at_snapshot_collection(self):
        options = dict(coverage="outage", historical_coverage="complete",
                       valid_at=8, require_revisions=True)
        change = replace(self.first, catalog_revision="c2", collected_at=6)
        past = self.read(self.first, self.second, change, **options)
        self.assertEqual(past["historical_unmapped"], ["idle"])
        disputed = self.read(self.first, self.second, replace(change, collected_at=5), **options)
        self.assertNotIn("historical_unmapped", disputed)
        self.assertEqual(disputed["historical_links"]["render"][0]["status"], "conflict")
