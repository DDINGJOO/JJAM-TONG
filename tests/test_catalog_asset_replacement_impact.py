from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import (
    AssetClaim, AssetReplacement, query_asset_replacement_impact,
)


SCOPE = ("north", "prod")
OLD = ("zone-a", "node", "7")
NEW = ("zone-b", "node", "7")
MOVE = AssetReplacement(*SCOPE, OLD, NEW, "register", 10, 12)
FIRST = AssetClaim(*SCOPE, "inbox", "a", OLD, "hosting", "declared", "manifest", 8, 10, 9)
SECOND = replace(FIRST, deployment="b", resource=NEW, valid_from=10, valid_until=18,
                 source="inventory", collected_at=11)
GRANTS = {(*SCOPE, OLD), (*SCOPE, NEW)}


def lookup(**changes):
    args = dict(organization=SCOPE[0], environment=SCOPE[1], prior=OLD, successor=NEW,
                known_at=12, claims=[FIRST, SECOND], replacements=[MOVE], coverage="complete",
                asset_grants=GRANTS, approved_sources={(*SCOPE, MOVE.source)})
    return query_asset_replacement_impact(**dict(args, **changes))


def sample(previous):
    # A flow document is not a typed CMDB feed and supplies no asset grants.
    actual = query_asset_replacement_impact(
        previous, None, organization=None, environment=None, prior=None, successor=None,
        known_at=None, asset_grants=set(), approved_sources=set())
    return dict(actual=actual, synthetic=dict(
        boundary=lookup(), late=lookup(known_at=11), restricted=lookup(asset_grants=set()),
        conflict=lookup(replacements=[MOVE, replace(MOVE, effective_at=9)]),
        missing=lookup(replacements=[])))


class ReplacementImpactTest(unittest.TestCase):
    def test_boundary_scope_and_provenance(self):
        claims = [FIRST, SECOND, replace(FIRST, deployment="expired", valid_until=9),
                  replace(SECOND, deployment="future", valid_from=11),
                  replace(SECOND, deployment="hidden", environment="stage"),
                  replace(FIRST, deployment="other", organization="south")]
        result = lookup(claims=claims, replacements=[MOVE, MOVE])
        self.assertEqual(result["status"], "candidates")
        self.assertEqual(result["replacementEvidence"], [{"source": "register", "collectedAt": 12}])
        self.assertEqual((result["traffic"], result["cause"]), ("unknown", "unknown"))
        for side, tick, claim in (("before", 9, FIRST), ("after", 10, SECOND)):
            snapshot = result[side]
            self.assertEqual(snapshot["validAt"], tick)
            self.assertEqual(snapshot["resource"], list(claim.resource))
            row, = snapshot["candidates"]
            self.assertEqual(row["deployment"], claim.deployment)
            self.assertEqual(row["serviceOwnerStatus"], "unknown")
            self.assertEqual(row["evidence"][0]["source"], claim.source)

    def test_authority_before_reading_and_scoped_source(self):
        for grants in (None, set(), {(*SCOPE, OLD)}, {(*SCOPE, NEW)}):
            self.assertEqual(lookup(asset_grants=grants, claims=[object()], replacements=object()),
                             {"status": "restricted"})
        self.assertEqual(lookup(approved_sources=set()), {"status": "restricted"})
        for patch in (dict(environment="stage"), dict(organization="south"), dict(source=""),
                      dict(source="unapproved"), dict(effective_at=None), dict(collected_at=True),
                      dict(effective_at=13), dict(prior=NEW, successor=OLD)):
            result = lookup(replacements=[replace(MOVE, **patch)])
            self.assertEqual(result["status"], "unknown")
            self.assertNotIn("before", result)

    def test_late_and_conflicting_reports(self):
        self.assertEqual(lookup(known_at=11)["status"], "unknown")
        third = ("zone-c", "volume", "19")
        for other in (replace(MOVE, effective_at=9), replace(MOVE, prior=third),
                      replace(MOVE, successor=third)):
            args = dict(asset_grants=GRANTS | {(*SCOPE, third)})
            result = lookup(replacements=[other, MOVE], **args)
            self.assertEqual(result, dict(status="conflict", reason="ambiguous_replacement"))
            self.assertEqual(lookup(replacements=[MOVE, replace(other, collected_at=13)], **args),
                             lookup())

    def test_missing_or_partial_inventory(self):
        self.assertEqual(lookup(claims=[FIRST, replace(SECOND, deployment="a")],
                                replacements=[])["status"], "unknown")
        self.assertEqual(lookup(claims=None)["status"], "unknown")
        self.assertEqual(lookup(coverage="partial")["status"], "partial")
        for claims in ([], [FIRST], [FIRST, replace(SECOND, collected_at=13)],
                       [FIRST, replace(SECOND, owner="")]):
            self.assertEqual(lookup(claims=claims)["status"], "partial")
        self.assertEqual(sample({})["actual"], dict(status="unknown", reason="unsupported_inventory"))
