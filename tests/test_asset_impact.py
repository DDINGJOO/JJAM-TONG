from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import RevisedAssetClaim, query_asset_impact


class AssetImpactTest(unittest.TestCase):
    def setUp(self):
        self.link = RevisedAssetClaim("org", "blue", "queue", "east",
                                      ("region", "cache", "17"), "infra", "observed",
                                      "audit", 3, 9, 6, "c2", "m3")
        self.scope = dict(organization="org", environment="blue", resource=self.link.resource,
                          valid_at=3, known_at=6, asset_grants={("org", "blue", self.link.resource)})

    def lookup(self, claims, **overrides):
        return query_asset_impact(claims, **{**self.scope, **overrides})

    def test_shared_resource_preserves_distinct_links_and_sources(self):
        peer = replace(self.link, service="portal", owner="platform", deployment="v2")
        other = replace(self.link, deployment="west")
        declaration = replace(self.link, source="catalog", kind="declared")
        result = self.lookup(iter([peer, other, self.link, declaration]))
        self.assertEqual(result["status"], "candidates")
        self.assertTrue(result["ownerConflict"])
        self.assertEqual(result["assetOwners"], ["infra", "platform"])
        rows = result["candidates"]
        self.assertEqual([(r["service"], r["deployment"]) for r in rows],
                         [("portal", "v2"), ("queue", "east"), ("queue", "west")])
        self.assertTrue(all(r["serviceOwnerStatus"] == "unknown" for r in rows))
        self.assertEqual([(e["source"], e["kind"], e["mappingRevision"])
                          for e in rows[1]["evidence"]],
                         [("audit", "observed", "m3"), ("catalog", "declared", "m3")])

    def test_scope_and_two_clocks(self):
        for changes in (dict(environment="red"), dict(organization="elsewhere"),
                        dict(resource=("other", "cache", "17")), dict(collected_at=7),
                        dict(valid_from=4), dict(valid_from=1, valid_until=3)):
            result = self.lookup([replace(self.link, **changes)])
            self.assertEqual(result["reason"], "no_matching_link")
            self.assertEqual(result["candidates"], [])
        self.assertEqual(self.lookup([self.link], valid_at=9)["status"], "unknown")

    def test_restricted_before_reading_inventory(self):
        for grants in (None, set(), {("org", "red", self.link.resource)}):
            self.assertEqual(self.lookup(object(), asset_grants=grants),
                             dict(status="restricted", candidates=[]))

    def test_missing_is_not_empty(self):
        self.assertEqual(self.lookup(None)["reason"], "missing_inventory")
        self.assertEqual(self.lookup([])["reason"], "no_matching_link")
        self.assertEqual(self.lookup([], resource=None)["reason"], "missing_scope")
        self.assertEqual(self.lookup([], known_at=False)["reason"], "missing_time")
        for changes in (dict(source=""), dict(deployment=None), dict(collected_at=True),
                        dict(valid_until=0), dict(kind="proposal")):
            result = self.lookup([self.link, replace(self.link, owner="other", **changes)])
            self.assertEqual(result["status"], "partial")
            self.assertFalse(result["ownerConflict"])
            self.assertEqual(len(result["candidates"][0]["evidence"]), 1)
