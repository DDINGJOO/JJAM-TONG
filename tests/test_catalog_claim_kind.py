import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class ClaimKindTest(unittest.TestCase):
    link = AssetClaim("lab", "dev", "map", "blue", ("dc", "queue", "8"),
                      "ops", "declared", "catalog", 2, 8, 4)
    seen = replace(link, kind="observed", source="probe")

    def read(self, *claims, **options):
        return query_assets(iter(claims), organization="lab", environment="dev",
                            service="map", valid_at=5, known_at=6, **options)

    def test_only_one_link_can_satisfy_all_conditions(self):
        rows = (self.link, replace(self.seen, deployment="green"),
                replace(self.seen, service="tiles", owner="data"))
        self.assertEqual(self.read(*rows, deployment="blue", claim_kind="observed"),
                         dict(status="unknown", assets=[]))
        for options in ({}, dict(claim_kind="observed"),
                        dict(deployment="blue", claim_kind="declared")):
            self.assertEqual(self.read(*rows, **options), dict(status="conflict", assets=[
                dict(resource=self.link.resource, claims=rows, status="conflict", owner=None)]))

    def test_missing_kind_and_invalid_filter(self):
        for kind in (None, "", "inferred"):
            with self.assertRaises(ValueError):
                self.read(self.link, claim_kind=kind)
            missing = replace(self.link, kind=kind)
            self.assertEqual(self.read(missing, claim_kind="observed"),
                             dict(status="partial", assets=[]))
            partial = self.read(missing, self.seen, claim_kind="observed")
            self.assertEqual(partial["status"], "partial")
            self.assertIsNone(partial["assets"][0]["owner"])

    def test_time_and_current_access(self):
        options = dict(deployment="blue", claim_kind="observed",
                       asset_grants={("lab", "dev", self.link.resource)})
        self.assertEqual(self.read(self.seen, **options)["status"], "complete")
        self.assertEqual(self.read(self.link, replace(self.seen, collected_at=7),
                                   replace(self.seen, valid_until=5), **options),
                         dict(status="unknown", assets=[]))
        options["asset_grants"] = set()
        self.assertEqual(self.read(self.seen, **options),
                         dict(status="restricted", reason="restricted", assets=[]))
