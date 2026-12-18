import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class ProviderScopeTest(unittest.TestCase):
    def setUp(self):
        self.queue = AssetClaim("lab", "test", "orders", "blue", ("east", "queue", "9"),
                                "ops", "declared", "registry", 1, 9, 3)
        self.peer = replace(self.queue, service="notify", owner="support", kind="observed")
        self.disk = replace(self.queue, resource=("east", "disk", "4"))
        self.other = replace(self.queue, resource=("east-2", "queue", "9"))

    def read(self, *rows, **filters):
        return query_assets(iter(rows), organization="lab", environment="test",
                            service="orders", valid_at=5, known_at=6, **filters)

    def test_scope_keeps_shared_conflicts_across_types(self):
        rows = (self.other, self.queue, self.peer, self.disk)
        self.assertEqual(len(self.read(*rows)["assets"]), 3)
        result = self.read(*rows, provider_scope="east")
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["assets"], [
            dict(resource=self.queue.resource, status="conflict", owner=None,
                 claims=(self.queue, self.peer)),
            dict(resource=self.disk.resource, status="complete", owner="ops", claims=(self.disk,)),
        ])
        self.assertEqual(self.read(*rows, provider_scope="east", resource_kind="disk"),
                         self.read(self.disk))
        self.assertEqual(self.read(*rows, provider_scope="east", resource_id=self.other.resource),
                         dict(status="unknown", assets=[]))

    def test_missing_scope_and_current_access(self):
        for value in (None, " ", 3):
            with self.assertRaises(ValueError):
                self.read(self.queue, provider_scope=value)
        missing = replace(self.queue, resource=("", "queue", "9"))
        self.assertEqual(self.read(missing, provider_scope="east"), dict(status="partial", assets=[]))
        self.assertEqual(self.read(self.queue, provider_scope="west"), dict(status="unknown", assets=[]))
        self.assertEqual(self.read(self.queue, provider_scope="east", asset_grants=set()),
                         dict(status="restricted", reason="restricted", assets=[]))
        result = self.read(self.queue, self.disk, provider_scope="east",
                           asset_grants={("lab", "test", self.disk.resource)})
        self.assertEqual(result, dict(status="partial", reason="restricted",
                                      assets=self.read(self.disk)["assets"]))
