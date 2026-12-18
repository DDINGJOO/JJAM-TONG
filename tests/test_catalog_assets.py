"""Synthetic shared asset ownership and as-of queries for #31."""

from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class CatalogAssetsTest(unittest.TestCase):
    def setUp(self):
        self.first = AssetClaim("lab", "east", "audio", "d1", ("site/a", "db", "9"),
                                "media", "declared", "registry", 2, 12, 3)
        self.peer = replace(self.first, service="video", deployment="d2",
                            kind="observed", source="inventory", collected_at=5)

    def lookup(self, *claims, valid=5, known=6):
        return query_assets(claims, organization="lab", environment="east",
                            service="audio", valid_at=valid, known_at=known)

    def test_shared_asset_keeps_both_sources(self):
        result = self.lookup(self.first, self.peer)
        self.assertEqual(result["status"], "complete")
        asset, = result["assets"]
        self.assertEqual(asset["owner"], "media")
        self.assertEqual(asset["claims"], (self.first, self.peer))

    def test_conflicting_peer_is_visible_only_when_valid_and_known(self):
        other = replace(self.peer, owner="platform", valid_from=4, valid_until=7)
        for valid, known in [(3, 6), (4, 4), (7, 6)]:
            self.assertEqual(self.lookup(self.first, other, valid=valid, known=known)
                             ["assets"][0]["owner"], "media")
        result = self.lookup(self.first, other, valid=4, known=5)
        self.assertEqual(result["status"], "conflict")
        asset, = result["assets"]
        self.assertIsNone(asset["owner"])
        self.assertEqual(asset["claims"], (self.first, other))

    def test_unrelated_scopes_and_native_id_reuse(self):
        other = replace(self.peer, owner="studio")
        result = self.lookup(self.first, replace(other, environment="west"),
                             replace(other, organization="neighbor"),
                             replace(other, resource=("site/b", "db", "9")))
        self.assertEqual(result["assets"][0]["claims"], (self.first,))
        self.assertEqual(self.lookup(other), dict(status="unknown", assets=[]))

    def test_empty_or_missing_evidence_never_confirms_ownership(self):
        self.assertEqual(self.lookup()["status"], "unknown")
        for field in ("owner", "source", "kind", "deployment"):
            result = self.lookup(self.first, replace(self.peer, **{field: ""}))
            self.assertEqual(result["status"], "partial")
            self.assertIsNone(result["assets"][0]["owner"])


if __name__ == "__main__":
    unittest.main()
