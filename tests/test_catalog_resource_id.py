import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class ResourceIdentityTest(unittest.TestCase):
    def setUp(self):
        self.key = ("site-a", "volume", "17")
        self.row = AssetClaim("org", "dev", "archive", "d1", self.key, "blue",
                              "declared", "inventory", 1, 10, 4)
        self.other = replace(self.row, resource=("site-b", "volume", "17"))

    def read(self, *rows, **options):
        return query_assets(iter(rows), organization="org", environment="dev",
                            service="archive", valid_at=5, known_at=6, **options)

    def test_exact_identity_preserves_peers_and_sources(self):
        peer = replace(self.row, service="reader", deployment="d2", owner="green",
                       kind="observed", source="collector", collected_at=6)
        rows = (self.other, self.row, peer, replace(self.row, resource=("site-a", "disk", "17")),
                replace(self.row, resource=("site-a", "volume", "170")))
        grants = {("org", "dev", row.resource) for row in rows}
        self.assertEqual(len(self.read(*rows, asset_grants=grants)["assets"]), 4)
        result = self.read(*rows, asset_grants=grants, resource_id=self.key)
        self.assertEqual(result, dict(status="conflict", assets=[
            dict(resource=self.key, claims=(self.row, peer), status="conflict", owner=None)
        ]))

    def test_time_and_empty_intersection(self):
        rows = (replace(self.row, valid_until=5), replace(self.row, collected_at=7), self.other)
        self.assertEqual(self.read(*rows, resource_id=self.key), dict(status="unknown", assets=[]))
        self.assertEqual(self.read(self.row, resource_id=self.key, resource_kind="disk"),
                         dict(status="unknown", assets=[]))
        self.assertEqual(self.read(*rows, self.row, resource_id=self.key), self.read(self.row))

    def test_missing_identity_and_revocation(self):
        for bad in (None, ("site-a", "volume"), (" ", "volume", "17"), list(self.key)):
            with self.assertRaises(ValueError):
                self.read(self.row, resource_id=bad)
        result = self.read(replace(self.row, resource=("", "volume", "17")), self.row,
                           resource_id=self.key)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["assets"][0]["owner"])
        for rows in ((), (self.row, self.other)):
            self.assertEqual(self.read(*rows, resource_id=self.key,
                                       asset_grants={("org", "dev", self.other.resource)}),
                             dict(status="restricted", reason="restricted", assets=[]))
