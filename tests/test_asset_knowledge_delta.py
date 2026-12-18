from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_asset_knowledge_delta


def knowledge_fixture():
    resource = ("zone", "volume", "77")
    base = AssetClaim("guild", "north", "compute", "blue", resource, "ops",
                      "declared", "catalog", 1, 5, 4)
    claims = [base, replace(base, collected_at=6, owner="storage", source="audit"),
              replace(base, collected_at=7, source="probe", kind="observed", deployment="green")]
    return claims, dict(organization="guild", environment="north", resource=resource,
                        valid_at=3, known_before=4, known_after=7,
                        asset_grants={("guild", "north", resource)})


class KnowledgeDeltaTest(unittest.TestCase):
    def test_late_owner_and_deployment_retain_provenance(self):
        claims, args = knowledge_fixture()
        base = claims[0]
        claims.extend([replace(base, environment="south", collected_at=6, owner="foreign"),
                       replace(base, valid_until=3, collected_at=5),
                       replace(base, collected_at=8)])
        result = query_asset_knowledge_delta(reversed(claims), **args)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["ownerConflict"], [False, True])
        self.assertEqual(result["assetOwners"], [["ops"], ["ops", "storage"]])
        self.assertEqual([(e["source"], e["deployment"], e["assetOwner"], e["collectedAt"],
                           e["serviceOwnerStatus"]) for e in result["lateEvidence"]],
                         [("audit", "blue", "storage", 6, "unknown"),
                          ("probe", "green", "ops", 7, "unknown")])
        self.assertEqual(query_asset_knowledge_delta(claims[:1], **args)["lateEvidence"], [])

    def test_missing_history_and_restricted_access(self):
        claims, args = knowledge_fixture()
        self.assertEqual(query_asset_knowledge_delta(None, **args)["reason"], "missing_inventory")
        other = replace(claims[0], environment="south")
        self.assertEqual(query_asset_knowledge_delta([other], **args)["reason"], "no_matching_link")
        result = query_asset_knowledge_delta(claims[1:], **args)
        self.assertEqual((result["status"], result["ownerConflict"]), ("partial", [None, True]))
        self.assertEqual(query_asset_knowledge_delta(claims, **dict(args, asset_grants=set())),
                         {"status": "restricted"})
        self.assertEqual(query_asset_knowledge_delta(claims, **dict(args, known_before=7)),
                         {"status": "mismatch", "reason": "time_order"})


if __name__ == "__main__":
    unittest.main()
