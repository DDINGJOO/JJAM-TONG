from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import (
    AssetClaim, query_asset_knowledge_delta, query_ownership_dispute,
)


class OwnershipDisputeTest(unittest.TestCase):
    def setUp(self):
        resource = ("tenant", "queue", "delivery")
        self.scope = dict(organization="house", environment="test", resource=resource,
                          asset_grants={("house", "test", resource)})
        self.old = AssetClaim("house", "test", "mail", "d1", resource, "east",
                              "declared", "registry", 0, 9, 1)
        self.new = replace(self.old, collected_at=4, owner="west", source="ledger")

    def delta(self, *claims):
        return query_asset_knowledge_delta([self.old, *claims], valid_at=2, known_before=3,
                                           known_after=6, **self.scope)

    def test_conflicting_reports_keep_independent_provenance(self):
        delta = self.delta(self.new, replace(self.old, source="later", collected_at=5),
                           replace(self.new, service="alerts", source="probe",
                                   deployment="d2", collected_at=6, kind="observed"))
        result = query_ownership_dispute(delta, **self.scope)
        self.assertEqual((result["status"], result["reason"]), ("partial", "earlier_source_unknown"))
        self.assertEqual([(p["late"]["source"], p["late"]["deployment"], p["late"]["collectedAt"])
                          for p in result["pairs"]], [("ledger", "d1", 4), ("probe", "d2", 6)])
        for pair in result["pairs"]:
            self.assertEqual(pair["earlier"], dict(assetOwner="east", source=None, sourceStatus="unknown"))
            self.assertEqual(pair["late"]["serviceOwnerStatus"], "unknown")
            self.assertEqual(pair["late"]["assetOwner"], "west")

    def test_same_owner_and_no_late_claims_are_distinct(self):
        for claims, reason in [([], "no_late_claims"), ([replace(self.new, owner="east")], "same_owner")]:
            result = query_ownership_dispute(self.delta(*claims), **self.scope)
            self.assertEqual((result["status"], result["reason"], result["pairs"]),
                             ("no_new_dispute", reason, []))

    def test_untrusted_or_incomplete_context(self):
        delta = self.delta(self.new)
        self.assertEqual(query_ownership_dispute(delta, **dict(self.scope, asset_grants=set())),
                         {"status": "restricted"})
        for value, status in [(None, "unknown"), (dict(delta, environment="elsewhere"), "mismatch"),
                              (dict(delta, lateEvidence=[]), "partial"),
                              (dict(delta, knownAt=[4, 6]), "partial")]:
            result = query_ownership_dispute(value, **self.scope)
            self.assertEqual(result["status"], status)
            self.assertNotIn("pairs", result)


if __name__ == "__main__":
    unittest.main()
