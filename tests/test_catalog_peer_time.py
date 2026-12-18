import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class PeerTimeTest(unittest.TestCase):
    def setUp(self):
        self.row = AssetClaim("lab", "east", "mix", "blue", ("site", "db", "7"),
                              "studio", "declared", "inventory", 1, 8, 2)
        self.peer = replace(self.row, service="voice", valid_until=1)
        self.other = replace(self.row, resource=("remote", "db", "7"))

    def read(self, *rows, **options):
        return query_assets(iter(rows), organization="lab", environment="east",
                            service="mix", valid_at=4, known_at=5, **options)

    def test_only_shared_resource_loses_owner_in_either_order(self):
        for peer in (self.peer, replace(self.peer, valid_from=None)):
            for rows in ((peer, self.row, self.other), (self.other, self.row, peer)):
                result = self.read(*rows)
                self.assertEqual(result["status"], "partial")
                self.assertEqual({a["resource"]: (a["status"], a["owner"])
                                  for a in result["assets"]},
                                 {self.row.resource: ("partial", None),
                                  self.other.resource: ("complete", "studio")})
            self.assertEqual(self.read(peer, self.other), self.read(self.other))
            self.assertEqual(self.read(peer)["status"], "unknown")

    def test_unresolved_resource_or_service_cannot_rule_out_sharing(self):
        for peer in (replace(self.peer, resource=("", "db", "7")),
                     replace(self.peer, resource=["site", "db", "7"]),
                     replace(self.peer, service=""), replace(self.peer, service="mix")):
            result = self.read(peer, self.other)
            self.assertEqual(result["status"], "partial")
            self.assertIsNone(result["assets"][0]["owner"])

    def test_visibility_precedes_time_error(self):
        grants = {("lab", "east", self.row.resource)}
        self.assertEqual(self.read(self.row, self.peer, asset_grants=grants)["status"], "partial")
        self.assertEqual(self.read(self.row, replace(self.peer, collected_at=6),
                                   asset_grants=grants), self.read(self.row))
        self.assertEqual(self.read(self.row, self.peer, asset_grants=set()),
                         dict(status="restricted", reason="restricted", assets=[]))
