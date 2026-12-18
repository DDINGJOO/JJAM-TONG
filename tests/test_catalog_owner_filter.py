import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class OwnerFilterTest(unittest.TestCase):
    base = AssetClaim("lab", "test", "relay", "blue", ("site", "disk", "42"),
                      "storage", "declared", "inventory", 1, 8, 3)
    peer = replace(base, service="archive", owner="media")

    def read(self, *rows, **options):
        return query_assets(rows, organization="lab", environment="test", service="relay",
                            deployment="blue", claim_source="inventory", claim_kind="declared",
                            valid_at=4, known_at=5, **options)

    def test_owner_selects_resource_without_resolving_conflict(self):
        other = replace(self.base, resource=("region", "disk", "42"), owner="media")
        self.assertEqual(self.read(other, self.base, claim_owner="storage"), dict(
            status="complete", assets=[dict(resource=self.base.resource, claims=(self.base,),
                                           status="complete", owner="storage")]))
        result = self.read(self.peer, other, self.base, claim_owner="storage", shared_only=True)
        self.assertEqual(result, dict(status="conflict", assets=[dict(
            resource=self.base.resource, claims=(self.peer, self.base), status="conflict", owner=None)]))

    def test_no_cross_link_or_stale_match(self):
        target = replace(self.base, owner="media")
        rows = (self.base, self.peer, replace(target, deployment="green"),
                replace(target, kind="observed"), replace(target, source="scanner"),
                replace(target, environment="live"), replace(target, collected_at=6),
                replace(target, valid_until=4))
        self.assertEqual(self.read(*rows, claim_owner="media"), dict(status="unknown", assets=[]))
        self.assertEqual(self.read(*rows)["status"], "conflict")

    def test_missing_and_restricted(self):
        missing = replace(self.base, owner="")
        self.assertEqual(self.read(missing, claim_owner="storage"), dict(status="partial", assets=[]))
        self.assertEqual(self.read(self.base, claim_owner="storage", asset_grants=set()),
                         dict(status="restricted", reason="restricted", assets=[]))
        for invalid in (None, " ", 1):
            with self.assertRaises(ValueError):
                self.read(self.base, claim_owner=invalid)
