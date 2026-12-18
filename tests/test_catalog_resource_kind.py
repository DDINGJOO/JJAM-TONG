import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class ResourceKindTest(unittest.TestCase):
    def setUp(self):
        self.row = AssetClaim("co", "west", "draw", "d1", ("zone", "queue", "42"),
                              "ink", "declared", "registry", 1, 10, 3)
        self.disk = replace(self.row, resource=("zone", "volume", "42"), owner="storage")

    def read(self, *rows, **options):
        return query_assets(iter(rows), organization="co", environment="west",
                            service="draw", valid_at=6, known_at=7, **options)

    def test_shared_claims_are_compared_within_type(self):
        peer = replace(self.row, service="render", kind="observed", owner="paint")
        rows = (self.disk, peer, self.row)
        self.assertEqual(len(self.read(*rows)["assets"]), 2)
        result = self.read(*rows, resource_kind="queue")
        self.assertEqual(result, dict(status="conflict", assets=[
            dict(resource=self.row.resource, claims=(peer, self.row), owner=None, status="conflict")
        ]))
        self.assertEqual(self.read(*rows, resource_kind="volume"), self.read(self.disk))
        self.assertEqual(self.read(*rows, resource_kind="vol"), dict(status="unknown", assets=[]))

    def test_uncertain_identity_and_cutoffs(self):
        bad = replace(self.row, resource=("zone", "", "42"))
        self.assertEqual(self.read(bad, resource_kind="queue")["status"], "partial")
        for hidden in (replace(bad, collected_at=8), replace(bad, valid_until=6)):
            self.assertEqual(self.read(hidden, self.row, resource_kind="queue"), self.read(self.row))
        for value in (None, " ", 3):
            with self.assertRaises(ValueError):
                self.read(self.row, resource_kind=value)

    def test_grants_precede_selection(self):
        grants = {("co", "west", self.row.resource)}
        result = self.read(self.disk, self.row, resource_kind="queue", asset_grants=grants)
        self.assertEqual(result, dict(status="partial", reason="restricted",
                                      assets=self.read(self.row)["assets"]))
        self.assertEqual(self.read(self.disk, self.row, resource_kind="volume", asset_grants=grants),
                         dict(status="restricted", reason="restricted", assets=[]))
