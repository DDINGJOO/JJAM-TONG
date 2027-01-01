"""Exercise coverage, authorization and time boundaries of the public gap query."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import (
    AssetClaim, CatalogSnapshot, query_catalog_registration_gaps,
)


class RegistrationGapBoundaryTest(unittest.TestCase):
    scope = ("transport", "yard")
    east = ("registry:x", "router", "east")
    west = ("registry:y", "switch", "west")
    snapshot = CatalogSnapshot(*scope, 20, 23, (west,), (east, west), ("relay", "meter"))
    event = AssetClaim(*scope, "relay", "one", east, "routes", "declared", "ledger", 20, 30, 25)

    def read(self, claims=(), **changes):
        return query_catalog_registration_gaps(claims, **{
            "snapshot": self.snapshot, "organization": self.scope[0], "environment": self.scope[1],
            "valid_at": 20, "known_at": 25,
            "asset_grants": {(*self.scope, self.east), (*self.scope, self.west)},
            "deployments": {"relay": ("one", "retired"), "meter": ("one",)},
            "service_grants": {(*self.scope, "relay"), (*self.scope, "meter")},
            "deployment_grants": {(*self.scope, name, deployment) for name, deployment in
                                  (("relay", "one"), ("relay", "retired"), ("meter", "one"))},
            "inventory_coverage": "complete", "link_coverage": "complete", **changes,
        })

    def test_incomplete_off_list_claim_prevents_absence_without_disclosing_endpoint(self):
        for service, deployment in (("dispatch", None), (None, "elsewhere"), (None, None)):
            claim = replace(self.event, resource=self.west, service=service, deployment=deployment)
            for granted in (True, False):
                grants = {(*self.scope, "relay"), (*self.scope, "meter")}
                if granted:
                    grants.add((*self.scope, "dispatch"))
                with self.subTest(service=service, deployment=deployment, granted=granted):
                    result = self.read([self.event, claim], service_grants=grants)
                    self.assertEqual(result["status"], "partial")
                    self.assertEqual([row["status"] for row in result["assets"]], ["linked", "unknown"])
                    self.assertNotIn("dispatch", repr(result))
                    self.assertNotIn("elsewhere", repr(result))

    def test_missing_scope_and_endpoint_cannot_certify_a_gap(self):
        for organization, environment in ((None, "yard"), ("transport", None), (None, None)):
            for service, deployment in (("remote", "canary"), ("remote", None), (None, "canary"), (None, None)):
                claim = replace(self.event, organization=organization, environment=environment,
                                service=service, deployment=deployment, resource=self.west)
                result = self.read([self.event, claim])
                self.assertEqual(result["status"], "partial")
                self.assertEqual([row["status"] for row in result["assets"]], ["linked", "unknown"])
                self.assertNotIn("remote", repr(result))
                self.assertNotIn("canary", repr(result))
                outside = replace(claim, organization="different")
                self.assertEqual(self.read([self.event, outside]), self.read([self.event]))

    def test_missing_coverage_never_confirms_absence_and_preserves_visible_evidence(self):
        for option, reason in (
            ({"inventory_coverage": "partial"}, "inventory_coverage_incomplete"),
            ({"link_coverage": "partial"}, "link_coverage_incomplete"),
            ({"link_coverage": "outage"}, "link_coverage_incomplete"),
            ({"link_coverage": "unknown"}, "link_coverage_incomplete"),
            ({"deployments": {"relay": ("one", "retired")}}, "link_scope_incomplete"),
            ({"deployments": {"relay": ("one", None, "retired"), "meter": ("one",)}}, "link_scope_incomplete"),
            ({"snapshot": replace(self.snapshot, discovered=(self.west, None))}, "invalid_inventory"),
        ):
            with self.subTest(option=option):
                result = self.read((self.event,), **option)
                self.assertEqual(result["status"], "partial")
                found, unknown = result["assets"]
                self.assertEqual(found["status"], "linked")
                self.assertEqual(unknown["status"], "unknown")
                self.assertIn(reason, unknown["reasons"])

    def test_missing_and_unidentified_inventories_remain_non_successful(self):
        for claims, reason in ((None, "link_inventory_unavailable"), ({}, "link_inventory_unavailable"),
                               ("", "link_inventory_unavailable"), ([None], "unidentified_link"),
                               ([replace(self.event, resource=("registry:x", "", ""))], "unidentified_link")):
            with self.subTest(claims=claims):
                result = self.read(claims)
                self.assertEqual(result["status"], "partial")
                self.assertEqual([row["status"] for row in result["assets"]], ["unknown", "unknown"])
                self.assertIn(reason, result["reasons"])
        self.assertEqual(self.read(snapshot=None), {"status": "unknown", "reasons": ["snapshot_unavailable"]})
        result = self.read(snapshot=replace(self.snapshot, registered=None))
        self.assertEqual((result["status"], result["assets"], result["reasons"]),
                         ("partial", [], ["invalid_inventory"]))

    def test_older_future_and_max_age_boundaries(self):
        for change in (dict(valid_at=21), dict(max_inventory_age=1)):
            with self.subTest(change=change):
                result = self.read([self.event], **change)
                self.assertEqual((result["status"], result["reasons"], result["assets"]),
                                 ("partial", ["stale_inventory"], []))
                self.assertEqual(result["inventory"], {"validAt": 20, "collectedAt": 23})
        self.assertEqual(self.read([self.event], max_inventory_age=2)["status"], "complete")
        for change in (dict(known_at=22), dict(valid_at=19),
                       dict(snapshot=replace(self.snapshot, collected_at=False))):
            with self.subTest(change=change):
                self.assertEqual(self.read(**change), {"status": "unknown", "reasons": ["snapshot_unavailable"]})
        for change in (dict(valid_at=True), dict(known_at="25"), dict(max_inventory_age=-1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read(**change)

    def test_scope_omission_discovered_in_claims_suppresses_a_false_gap(self):
        discovered = ("registry:z", "controller", "dock")
        options = dict(
            snapshot=replace(self.snapshot, discovered=(discovered,)),
            asset_grants={(*self.scope, resource) for resource in (self.east, self.west, discovered)},
            service_grants={(*self.scope, service) for service in ("relay", "meter", "external")},
            deployment_grants={(*self.scope, service, deployment) for service, deployment in
                               (("relay", "one"), ("relay", "retired"), ("meter", "one"),
                                ("relay", "drifted"), ("external", "one"))},
        )
        for service, deployment in (("relay", "drifted"), ("external", "one")):
            for resource in (self.east, discovered):
                with self.subTest(service=service, deployment=deployment, resource=resource):
                    claim = replace(self.event, service=service, deployment=deployment, resource=resource)
                    result = self.read([claim, self.event], **options)
                    self.assertEqual(result["status"], "partial")
                    self.assertEqual(result["reasons"], ["link_scope_incomplete"])
                    found, unknown = result["assets"]
                    self.assertEqual(found["links"], [{"service": "relay", "deployment": "one"}])
                    self.assertEqual(unknown, {"resource": list(self.west), "status": "unknown",
                                               "reasons": ["link_scope_incomplete"], "links": []})
                    self.assertNotIn(deployment if service == "relay" else service, repr(result))
                    self.assertNotIn(discovered[0], repr(result))
                    for missing in (dict(environment=None), dict(organization=None),
                                    dict(environment=None, organization=None)):
                        partial = replace(claim, **missing)
                        self.assertEqual(self.read([self.event, partial], **options), result)
        self.assertEqual(self.read([self.event], **options)["assets"][1]["status"], "unlinked")
        omitted = replace(self.event, deployment="drifted", resource=discovered)
        for changes in (
            dict(snapshot=replace(self.snapshot, discovered=())),
            dict(asset_grants={(*self.scope, self.east), (*self.scope, self.west)}),
        ):
            with self.subTest(changes=changes):
                options_with_exclusion = {**options, **changes}
                self.assertEqual(self.read([self.event, omitted], **options_with_exclusion),
                                 self.read([self.event], **options_with_exclusion))

    def test_bad_identified_claim_marks_only_its_asset_uncertain(self):
        for change in (dict(valid_until=None), dict(valid_until=20, valid_from=21),
                       dict(collected_at=False), dict(source=""), dict(deployment=None),
                       dict(service=""), dict(kind="candidate"), dict(environment=None)):
            with self.subTest(change=change):
                bad = replace(self.event, resource=self.west, **change)
                for coverage in ("complete", "partial"):
                    result = self.read([bad, self.event], link_coverage=coverage)
                    good, uncertain = result["assets"]
                    self.assertEqual(good["links"], [{"service": "relay", "deployment": "one"}])
                    self.assertEqual(good["status"], "linked")
                    self.assertEqual(uncertain["status"], "unknown")
                    self.assertIn("incomplete_mapping", uncertain["reasons"])
        result = self.read([self.event, replace(self.event, source="")])
        self.assertEqual([row["status"] for row in result["assets"]], ["partial", "unlinked"])
        self.assertEqual(result["assets"][0]["links"], [{"service": "relay", "deployment": "one"}])

    def test_asset_grants_apply_to_historical_and_partially_covered_queries(self):
        for change in (
            dict(inventory_coverage="denied"),
            dict(asset_grants=set()),
            dict(asset_grants={("transport", "elsewhere", self.east)}),
            dict(asset_grants={("another", "yard", self.east)}),
            dict(asset_grants={(*self.scope, ("elsewhere", "disk", "7"))}),
            dict(snapshot=replace(self.snapshot, organization="other")),
            dict(snapshot=replace(self.snapshot, environment="other")),
        ):
            with self.subTest(change=change):
                self.assertEqual(self.read([self.event], **change), {"status": "restricted"})

        result = self.read([replace(self.event, resource=self.west)], link_coverage="partial",
                           deployments={"relay": ("one",)}, asset_grants={(*self.scope, self.east)})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reasons"], ["inventory_restricted", "link_coverage_incomplete",
                                             "link_scope_incomplete"])
        self.assertEqual([(row["resource"], row["status"]) for row in result["assets"]],
                         [(list(self.east), "unknown")])
        self.assertNotIn("registry:y", repr(result))

    def test_service_or_deployment_revocation_blocks_negative_without_exposing_hidden_links(self):
        hidden = replace(self.event, service="meter", resource=self.west, source="private-feed")
        for change in (
            dict(service_grants={(*self.scope, "relay"), ("other", "yard", "meter")}),
            dict(deployment_grants={(*self.scope, "relay", "one"), (*self.scope, "relay", "retired"),
                                    ("transport", "elsewhere", "meter", "one")}),
        ):
            with self.subTest(change=change):
                result = self.read([self.event, hidden], **change)
                self.assertEqual(result, self.read([self.event], **change))
                self.assertEqual(result["reasons"], ["links_restricted"])
                self.assertEqual([row["status"] for row in result["assets"]], ["linked", "unknown"])
                self.assertNotIn("meter", repr(result))
                self.assertNotIn("private-feed", repr(result))
        for change in (dict(link_coverage="denied"), dict(service_grants=None),
                       dict(deployment_grants=None)):
            with self.subTest(change=change):
                result = self.read([self.event, hidden], **change)
                self.assertEqual([row["status"] for row in result["assets"]], ["unknown", "unknown"])
                self.assertEqual([row["links"] for row in result["assets"]], [[], []])
                self.assertIn("links_restricted", result["reasons"])

    def test_omitted_ungranted_endpoints_block_absence_without_identifying_the_link(self):
        cases = (
            (replace(self.event, deployment="sealed"), {}),
            (replace(self.event, service="closed", deployment="one"), {
                "deployment_grants": {(*self.scope, "relay", "one"), (*self.scope, "relay", "retired"),
                                      (*self.scope, "meter", "one"), (*self.scope, "closed", "one")},
            }),
        )
        for hidden, options in cases:
            with self.subTest(hidden=hidden):
                baseline = self.read([self.event], **options)
                self.assertEqual(baseline["assets"][1]["status"], "unlinked")
                hidden = replace(hidden, source="private-feed", owner="private-owner")
                evidence = self.read([self.event, hidden], **options)
                self.assertEqual(evidence["status"], "partial")
                self.assertEqual(evidence["reasons"], ["links_restricted"])
                self.assertEqual(evidence["assets"][0], baseline["assets"][0])
                self.assertEqual(evidence["assets"][1], {
                    "resource": list(self.west), "status": "unknown",
                    "reasons": ["links_restricted"], "links": [],
                })
                self.assertEqual(self.read([replace(hidden, resource=self.west), self.event], **options),
                                 evidence)
                for private in ("sealed", "closed", "private-feed", "private-owner"):
                    self.assertNotIn(private, repr(evidence))
                for irrelevant in (replace(hidden, organization="other"), replace(hidden, environment="other"),
                                   replace(hidden, valid_until=20, valid_from=19),
                                   replace(hidden, collected_at=26),
                                   replace(hidden, resource=("elsewhere", "disk", "7"))):
                    self.assertEqual(self.read([self.event, irrelevant], **options), baseline)

    def test_incomplete_endpoint_requires_possible_visible_scope(self):
        baseline = self.read([self.event])
        unknown_service = replace(self.event, service=None, deployment="sealed", resource=self.west)
        omitted = self.read([self.event, unknown_service])
        self.assertEqual(omitted["assets"][0], baseline["assets"][0])
        self.assertEqual(omitted["assets"][1]["status"], "unknown")
        self.assertNotIn("sealed", repr(omitted))
        possible = self.read([self.event, replace(unknown_service, deployment="retired")])
        self.assertEqual(possible["assets"][1]["reasons"], ["incomplete_mapping"])
        no_deployments = dict(deployments={"relay": (), "meter": ()}, deployment_grants=set())
        empty_baseline = self.read(**no_deployments)
        self.assertEqual(empty_baseline["status"], "complete")
        incomplete = self.read([replace(unknown_service, deployment=None)], **no_deployments)
        self.assertEqual(incomplete["status"], "partial")
        self.assertEqual(incomplete["assets"][1]["status"], "unknown")
        known_service = replace(unknown_service, service="relay", deployment=None)
        self.assertEqual(self.read([known_service], **no_deployments)["assets"][1]["reasons"],
                         ["incomplete_mapping"])

    def test_hidden_claims_cannot_change_scope_or_mapping_diagnostics(self):
        hidden = replace(self.event, service="meter", resource=self.west)
        cases = (
            (dict(service_grants={(*self.scope, "relay")}, deployment_grants={
                (*self.scope, "relay", "one"), (*self.scope, "relay", "retired"),
                (*self.scope, "meter", "one"), (*self.scope, "meter", "off-list"),
            }), (hidden, replace(hidden, deployment=None), replace(hidden, deployment="off-list"),
                 replace(hidden, resource=None))),
            (dict(deployments={"relay": ("one", "retired"), "meter": ("one", "canary")},
                  deployment_grants={(*self.scope, "relay", "one"), (*self.scope, "relay", "retired"),
                                     (*self.scope, "meter", "canary"),
                                     ("transport", "elsewhere", "meter", "off-list")}),
             (hidden, replace(hidden, deployment=None), replace(hidden, deployment="off-list"),
              replace(hidden, resource=None), replace(hidden, service=None))),
        )
        for options, variants in cases:
            for coverage in ("complete", "partial"):
                baseline = self.read([self.event], link_coverage=coverage, **options)
                self.assertIn("links_restricted", baseline["reasons"])
                self.assertEqual([row["status"] for row in baseline["assets"]], ["linked", "unknown"])
                for claim in variants:
                    with self.subTest(options=options, coverage=coverage, claim=claim):
                        self.assertEqual(self.read([self.event, claim], link_coverage=coverage, **options),
                                         baseline)
        restricted_meter = dict(service_grants={(*self.scope, "relay")})
        visible_bad = replace(self.event, deployment=None, resource=self.west)
        result = self.read([self.event, visible_bad], **restricted_meter)
        self.assertEqual(result["assets"][1]["reasons"], ["incomplete_mapping", "links_restricted"])


if __name__ == "__main__":
    unittest.main()
