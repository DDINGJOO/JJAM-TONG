import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import RevisedAssetClaim, query_assets


class ConflictSelectionTest(unittest.TestCase):
    base = RevisedAssetClaim("lab", "qa", "worker", "west", ("local", "queue", "q"),
                             "ops", "declared", "catalog", 1, 10, 2, "c1", "m1")
    peer = replace(base, service="sender", owner="data", source="probe",
                   kind="observed", valid_from=4, collected_at=6)
    normal = replace(base, resource=("other", "queue", "q"))

    def read(self, *rows, **options):
        return query_assets(iter((self.base, *rows)), organization="lab", environment="qa",
                            service="worker", valid_at=4, known_at=6, **options)

    def test_keep_both_sources_on_selected_asset(self):
        self.assertEqual(len(self.read(self.normal, self.peer)["assets"]), 2)
        result = self.read(self.normal, self.peer, conflicts_only=True, claim_source="catalog")
        self.assertEqual(result, dict(status="conflict", assets=[
            dict(resource=self.base.resource, owner=None, status="conflict",
                 claims=(self.base, self.peer))]))

    def test_exclude_outside_window_and_scope(self):
        for row in (replace(self.peer, collected_at=7), replace(self.peer, valid_from=5),
                    replace(self.peer, valid_from=1, valid_until=4),
                    replace(self.peer, organization="other")):
            self.assertEqual(self.read(row, conflicts_only=True), dict(status="unknown", assets=[]))

    def test_revision_conflict_requires_same_link_and_opt_in(self):
        changed = replace(self.base, mapping_revision="m2")
        self.assertEqual(self.read(changed, conflicts_only=True)["assets"], [])
        options = dict(conflicts_only=True, require_revisions=True)
        self.assertEqual(self.read(changed, **options)["status"], "conflict")
        self.assertEqual(self.read(replace(changed, deployment="east"), **options)["assets"], [])
        for row in (replace(changed, catalog_revision=""), replace(self.peer, owner="")):
            self.assertEqual(self.read(row, self.normal, **options), dict(status="partial", assets=[]))

    def test_revoked_and_invalid_filter(self):
        self.assertEqual(self.read(self.peer, conflicts_only=True, asset_grants=set()),
                         dict(status="restricted", reason="restricted", assets=[]))
        with self.assertRaises(ValueError):
            self.read(conflicts_only=1)
