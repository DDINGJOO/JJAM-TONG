import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class DeploymentAssetsTest(unittest.TestCase):
    def setUp(self):
        self.link = AssetClaim("org", "dev", "writer", "east", ("site", "disk", "1"),
                               "ops", "declared", "catalog", 1, 10, 3)
        self.west = replace(self.link, deployment="west", resource=("site", "disk", "2"))

    def read(self, *rows, **options):
        return query_assets(iter(rows), organization="org", environment="dev",
                            service="writer", valid_at=5, known_at=6, **options)

    def test_same_link_selects_asset_and_preserves_shared_conflicts(self):
        unrelated = replace(self.west, service="reader", deployment="east")
        sibling = replace(self.link, deployment="west", owner="storage")
        peer = replace(self.link, service="reader", deployment="north", owner="data",
                       kind="observed", source="probe")
        rows = (self.west, unrelated, sibling, peer, self.link)
        grants = {("org", "dev", row.resource) for row in rows}
        self.assertEqual(len(self.read(*rows)["assets"]), 2)
        self.assertEqual(self.read(*rows, deployment="east", asset_grants=grants),
                         dict(status="conflict", assets=[
                             dict(resource=self.link.resource, claims=(sibling, peer, self.link),
                                  owner=None, status="conflict")]))
        self.assertEqual(self.read(self.west, unrelated, deployment="east"),
                         dict(status="unknown", assets=[]))

    def test_time_and_resource_intersection(self):
        rows = (self.west, replace(self.link, collected_at=7), replace(self.link, valid_until=5))
        self.assertEqual(self.read(*rows, deployment="east"), dict(status="unknown", assets=[]))
        self.assertEqual(self.read(*rows, self.link, deployment="east",
                                   resource_id=self.link.resource), self.read(self.link))
        self.assertEqual(self.read(self.west, self.link, deployment="east",
                                   resource_id=self.west.resource), dict(status="unknown", assets=[]))

    def test_missing_deployment_and_revocation(self):
        for bad in (None, " ", 1):
            with self.assertRaises(ValueError):
                self.read(self.link, deployment=bad)
        unknown = replace(self.west, deployment="")
        self.assertEqual(self.read(unknown, deployment="east"), dict(status="partial", assets=[]))
        result = self.read(unknown, self.link, deployment="east")
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["assets"][0]["owner"])
        self.assertEqual(self.read(self.link, deployment="east", asset_grants=set()),
                         dict(status="restricted", reason="restricted", assets=[]))
