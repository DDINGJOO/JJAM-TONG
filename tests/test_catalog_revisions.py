"""Synthetic historical catalog queries."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, RevisedAssetClaim, query_assets


class RevisionTest(unittest.TestCase):
    def setUp(self):
        self.before = RevisedAssetClaim(
            "lab", "east", "audio", "d1", ("site/a", "host", "9"),
            "media", "declared", "registry", 1, 5, 2, "c1", "m3")
        self.after = replace(self.before, deployment="d2", resource=("aws/b", "ecs", "9"),
                             owner="cloud", source="inventory", kind="observed",
                             valid_from=5, valid_until=12, collected_at=6,
                             catalog_revision="c2", mapping_revision="m7")

    def lookup(self, *rows, valid=4, known=9, **options):
        return query_assets(rows, organization="lab", environment="east", service="audio",
                            valid_at=valid, known_at=known, **options)

    def test_move_and_collection_boundary(self):
        rows = (self.after, self.before)
        for tick, row in [(4, self.before), (5, self.after)]:
            result = self.lookup(*rows, valid=tick, require_revisions=True)
            self.assertEqual(result["status"], "complete")
            asset, = result["assets"]
            self.assertEqual(asset["claims"], (row,))
            self.assertEqual(asset["owner"], row.owner)
        self.assertEqual(self.lookup(*rows, valid=5, known=5, require_revisions=True),
                         dict(status="unknown", assets=[]))

    def test_late_correction_retains_both_claims(self):
        for field in ("catalog_revision", "mapping_revision", "owner"):
            correction = replace(self.before, collected_at=8, **{field: "corrected"})
            rows = (self.before, correction)
            earlier = self.lookup(*rows, known=7, require_revisions=True)
            self.assertEqual(earlier["assets"][0]["claims"], (self.before,))
            result = self.lookup(*rows, known=8, require_revisions=True)
            self.assertEqual(result["status"], "conflict")
            self.assertIsNone(result["assets"][0]["owner"])
            self.assertEqual(result["assets"][0]["claims"], rows)

    def test_shared_asset_has_independent_service_versions(self):
        peer = replace(self.before, service="video", mapping_revision="m9")
        result = self.lookup(peer, self.before, require_revisions=True)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["assets"][0]["claims"], (peer, self.before))

    def test_legacy_and_missing_versions(self):
        legacy = AssetClaim("lab", "east", "audio", "d1", self.before.resource,
                            "media", "declared", "registry", 1, 5, 2)
        self.assertEqual(self.lookup(legacy)["status"], "complete")
        for row in (legacy, replace(self.before, catalog_revision=" "),
                    replace(self.before, mapping_revision=None)):
            result = self.lookup(row, require_revisions=True)
            self.assertEqual(result["status"], "partial")
            self.assertIsNone(result["assets"][0]["owner"])
