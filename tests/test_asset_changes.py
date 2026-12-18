from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, compare_asset_changes, query_asset_impact


def asset_fixture():
    resource = ("district", "queue", "36")
    grants = {("studio", "east", resource)}
    claim = AssetClaim("studio", "east", "ledger", "one", resource, "ops",
                       "declared", "catalog", 1, 8, 1)

    def snapshot(at, *claims):
        return query_asset_impact(claims, organization="studio", environment="east",
                                  resource=resource, valid_at=at, known_at=at, asset_grants=grants)

    before = snapshot(2, claim, replace(claim, service="tax"))
    after = snapshot(5, replace(claim, deployment="two"),
                     replace(claim, service="audit", source="inventory", owner="data"))
    return before, after, grants


class AssetChangesTest(unittest.TestCase):
    def test_deployment_rotation_is_not_a_service_change(self):
        old, new, grants = asset_fixture()
        result = compare_asset_changes(old, new, asset_grants=grants)
        self.assertEqual(result["ownerConflict"], [False, True])
        self.assertTrue(result["ownerClaimsChanged"])
        rows = result["services"]
        self.assertEqual([(s["service"], s["change"]) for s in rows],
                         [("audit", "added"), ("ledger", "retained"), ("tax", "removed")])
        self.assertEqual(rows[1]["before"], [dict(deployment="one", sources=["catalog"])])
        self.assertEqual(rows[1]["after"][0]["deployment"], "two")
        self.assertTrue(all(s["serviceOwnerStatus"] == "unknown" for s in rows))

    def test_scope_and_time(self):
        old, new, grants = asset_fixture()
        for patch in (dict(environment="other"), dict(resource=["district", "queue", "37"]),
                      dict(knownAt=1), dict(validAt=2)):
            result = compare_asset_changes(old, dict(new, **patch), asset_grants=grants)
            self.assertEqual(result["status"], "mismatch")
            self.assertNotIn("services", result)
        self.assertEqual(compare_asset_changes(old, new, asset_grants=set()),
                         dict(status="restricted"))

    def test_missing_or_invalid_evidence_never_means_removal(self):
        old, new, grants = asset_fixture()
        for value in (None, dict(status="unknown"), dict(new, status="partial"),
                      dict(new, candidates=[]), dict(new, assetOwners=["ops"])):
            self.assertNotIn("services", compare_asset_changes(old, value, asset_grants=grants))
        new["candidates"][0]["evidence"][0]["collectedAt"] = 6
        self.assertEqual(compare_asset_changes(old, new, asset_grants=grants)["status"], "partial")


if __name__ == "__main__":
    unittest.main()
