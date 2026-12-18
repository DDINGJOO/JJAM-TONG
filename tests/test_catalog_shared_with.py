import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class SharedAssetTest(unittest.TestCase):
    primary = AssetClaim("lab", "dev", "map", "blue", ("dc", "queue", "8"),
                         "ops", "observed", "probe", 2, 8, 4)
    peer = replace(primary, service="tiles", deployment="red", kind="declared",
                   source="catalog", valid_from=5, collected_at=6)

    def read(self, *rows, **options):
        return query_assets(iter(rows), organization="lab", environment="dev",
                            service="map", valid_at=5, known_at=6, **options)

    def test_intersection_retains_all_claims(self):
        other = replace(self.primary, service="route", owner="data")
        rows = (other, self.peer, self.primary)
        solo = replace(self.primary, resource=("dc", "queue", "9"))
        self.assertEqual(len(self.read(*rows, solo)["assets"]), 2)
        self.assertEqual(self.read(*rows, solo, shared_with="tiles", deployment="blue",
                                   claim_kind="observed"), dict(status="conflict", assets=[
            dict(resource=self.primary.resource, claims=rows, status="conflict", owner=None)]))
        self.assertEqual(self.read(*rows, shared_with="tiles", deployment="red"),
                         dict(status="unknown", assets=[]))

    def test_only_active_visible_peers_in_same_scope(self):
        for change in (dict(environment="qa"), dict(organization="west"),
                       dict(resource=("east", "queue", "8")), dict(service="route"),
                       dict(valid_from=2, valid_until=5), dict(collected_at=7)):
            self.assertEqual(self.read(self.primary, replace(self.peer, **change),
                                       shared_with="tiles"), dict(status="unknown", assets=[]))
        self.assertEqual(self.read(self.primary, replace(self.peer, valid_until=None),
                                   shared_with="tiles"), dict(status="partial", assets=[]))

    def test_access_and_distinct_service(self):
        grants = {("lab", "dev", self.primary.resource)}
        options = dict(shared_with="tiles", asset_grants=grants)
        self.assertEqual(self.read(self.primary, self.peer, **options)["status"], "complete")
        grants.clear()
        self.assertEqual(self.read(self.primary, self.peer, **options),
                         dict(status="restricted", reason="restricted", assets=[]))
        for invalid in ("map", " ", None, 7):
            with self.assertRaises(ValueError):
                self.read(self.primary, shared_with=invalid)
