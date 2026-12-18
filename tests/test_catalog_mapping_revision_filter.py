import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, RevisedAssetClaim, query_assets


class MappingRevisionFilterTest(unittest.TestCase):
    link = RevisedAssetClaim("lab", "dev", "relay", "west", ("site", "disk", "3"),
                             "ops", "declared", "inventory", 1, 10, 2, "c3", "m5")

    def read(self, *claims, revision="m5", **options):
        return query_assets(claims, organization="lab", environment="dev", service="relay",
                            valid_at=5, known_at=6, claim_source="inventory",
                            claim_mapping_revision=revision, **options)

    def test_keeps_other_versions_and_owner_disputes(self):
        old = replace(self.link, mapping_revision="m4")
        unrelated = replace(old, resource=("cloud", "disk", "3"))
        result = self.read(old, unrelated, self.link, require_revisions=True, conflicts_only=True)
        self.assertEqual(result, dict(status="conflict", assets=[dict(
            resource=self.link.resource, claims=(old, self.link), status="conflict", owner=None)]))
        peer = replace(old, service="archive", owner="backup")
        asset, = self.read(self.link, peer, claim_owner="ops")["assets"]
        self.assertEqual(asset["claims"], (self.link, peer))
        self.assertEqual(asset["status"], "conflict")
        self.assertIsNone(asset["owner"])

    def test_all_filters_must_match_one_current_link(self):
        other = replace(self.link, catalog_revision="m5", mapping_revision="m4")
        self.assertEqual(self.read(other, replace(self.link, source="probe"),
                                   replace(self.link, owner="other"),
                                   replace(self.link, service="archive"),
                                   replace(self.link, collected_at=7), claim_owner="ops"),
                         dict(status="unknown", assets=[]))
        self.assertEqual(self.read(self.link)["status"], "complete")

    def test_missing_and_restricted(self):
        legacy = AssetClaim("lab", "dev", "relay", "west", ("site", "disk", "3"),
                            "ops", "declared", "inventory", 1, 10, 2)
        for row in (legacy, replace(self.link, mapping_revision=" ")):
            self.assertEqual(self.read(row), dict(status="partial", assets=[]))
        self.assertEqual(self.read(self.link, asset_grants=set()),
                         dict(status="restricted", reason="restricted", assets=[]))
        for value in (None, " ", 5):
            with self.assertRaises(ValueError):
                self.read(self.link, revision=value)
