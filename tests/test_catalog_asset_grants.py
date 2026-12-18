from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class AssetGrantTest(unittest.TestCase):
    def setUp(self):
        self.row = AssetClaim("lab", "east", "audio", "v2", ("site", "db", "7"),
                              "media", "declared", "catalog", 1, 9, 2)
        self.key = ("lab", "east", self.row.resource)

    def lookup(self, rows, **options):
        return query_assets(rows, organization="lab", environment="east",
                            service="audio", valid_at=4, known_at=5, **options)

    def test_only_visible_peer_group_contributes(self):
        peer = replace(self.row, service="photo")
        hidden = replace(self.row, resource=("other", "db", "7"), source="private")
        rows = [hidden, peer, replace(hidden, service="secret", owner="another"), self.row]
        visible = self.lookup([peer, self.row])
        self.assertEqual(visible["status"], "complete")
        self.assertEqual(self.lookup(rows, asset_grants={self.key}),
                         dict(visible, status="partial", reason="restricted"))

    def test_revocation_and_scope(self):
        grants = {self.key}
        self.assertEqual(self.lookup([self.row], asset_grants=grants)["status"], "complete")
        grants.clear()
        for denied in (grants, {("lab", "west", self.row.resource)},
                       {("org", "east", self.row.resource)}, {self.row.resource}):
            self.assertEqual(self.lookup([self.row], asset_grants=denied),
                             dict(status="restricted", assets=[], reason="restricted"))
        self.assertEqual(self.lookup([self.row], asset_grants=None)["status"], "restricted")

    def test_no_current_link_is_distinct(self):
        rows = [replace(self.row, collected_at=6), replace(self.row, valid_until=4),
                replace(self.row, service="elsewhere"), replace(self.row, environment="west")]
        self.assertEqual(self.lookup(rows, asset_grants=set()), dict(status="unknown", assets=[]))
