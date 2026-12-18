import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class SharedOnlyTest(unittest.TestCase):
    base = AssetClaim("lab", "qa", "reader", "a", ("zone", "disk", "5"),
                      "storage", "declared", "inventory", 1, 9, 3)
    peer = replace(base, service="writer", deployment="b", kind="observed",
                   source="sensor", valid_from=4, collected_at=6)

    def read(self, *others, shared_only=True, **options):
        return query_assets(iter((self.base, *others)), organization="lab", environment="qa",
                            service="reader", valid_at=4, known_at=6,
                            shared_only=shared_only, **options)

    def test_distinct_service_on_same_resource(self):
        self.assertEqual(self.read(shared_only=False)["status"], "complete")
        for row in (replace(self.base, deployment="b"), replace(self.peer, environment="prod"),
                    replace(self.peer, resource=("other", "disk", "5")),
                    replace(self.peer, valid_from=1, valid_until=4),
                    replace(self.peer, collected_at=7)):
            self.assertEqual(self.read(row), dict(status="unknown", assets=[]))
        self.assertEqual(self.read(self.peer)["status"], "complete")

    def test_named_peer_and_conflicting_evidence(self):
        third = replace(self.peer, service="backup", owner="archive")
        self.assertEqual(self.read(third, shared_with="writer"), dict(status="unknown", assets=[]))
        result = self.read(self.peer, third, deployment="a", shared_with="writer")
        self.assertEqual(result, dict(status="conflict", assets=[
            dict(resource=self.base.resource, owner=None, status="conflict",
                 claims=(self.base, self.peer, third))]))

    def test_uncertain_peer_cannot_establish_sharing(self):
        uncertain = replace(self.peer, valid_until=None)
        self.assertEqual(self.read(uncertain), dict(status="partial", assets=[]))
        result = self.read(uncertain, replace(self.peer, service="backup"))
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["assets"][0]["owner"])

    def test_grants_and_option_type(self):
        grants = {("lab", "qa", self.base.resource)}
        self.assertEqual(self.read(self.peer, asset_grants=grants)["status"], "complete")
        grants.clear()
        self.assertEqual(self.read(self.peer, asset_grants=grants),
                         dict(status="restricted", reason="restricted", assets=[]))
        with self.assertRaises(ValueError):
            self.read(self.peer, shared_only=1)
