from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_change_failure_downstream import downstream_sample
from jjamtong.tools.evidence_web.flow_join import (
    DeploymentTeamClaim, query_change_failure_downstream, query_downstream_contacts,
)


def contact_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_change_request_outcomes": evidence["componentChangeRequestOutcomes"]})
    data, kw = downstream_sample(prior)
    page = (query_change_failure_downstream(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_change_failure_downstream"]["synthetic"])
    call = page["references"][0]
    run = kw["failures"][0].target
    team = DeploymentTeamClaim(run.organization, run.environment, run.service, run.deployment,
                               run.build, "on-call", "roster", 9, 11, 12)
    old = replace(team, team="former", valid_from=5, valid_until=9)
    owner = replace(kw["mappings"][0][1], owner="storage", source="catalog")
    return data, dict(kw, downstream_page=page, selected_call=call, contact_execution=run,
                      service_assignments=[(run, old), (run, team)], asset_owners=[(run, owner)],
                      service_permissions={run}, ownership_permissions={(run, call["assetSha256"])},
                      service_coverage="complete", ownership_coverage="complete")


def contact_results(evidence):
    data, kw = contact_sample(evidence)
    run, owner = kw["asset_owners"][0]
    team = kw["service_assignments"][1][1]

    def query(**patch):
        return query_downstream_contacts(data, **dict(kw, **patch))

    return dict(actual=query_downstream_contacts(data), synthetic=query(),
                empty=query(service_assignments=[], asset_owners=[]),
                ownerOnly=query(service_assignments=[]),
                mismatch=query(selected_call=dict(kw["selected_call"], callSourceSha256="1"*64)),
                build=query(contact_execution=replace(run, build="other")),
                conflict=query(asset_owners=[(run, owner), (run, replace(owner, owner="another"))]),
                gap=query(ownership_coverage="unknown"),
                late=query(service_assignments=[(run, replace(team, collected_at=13))]),
                restricted=query(ownership_permissions=set()))


class DownstreamContactsTest(unittest.TestCase):
    def test_contact_evidence(self):
        results = contact_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", "unknown"), (page["status"], page["actualOwnership"]))
        team, = page["serviceTeams"]["references"]
        owner, = page["assetOwners"]["references"]
        self.assertEqual(sha256(b"on-call").hexdigest(), team["teamSha256"])
        self.assertEqual(sha256(b"storage").hexdigest(), owner["ownerSha256"])
        for row, source, bounds in ((team, b"roster", (9, 11, 12)), (owner, b"catalog", (8, 12, 11))):
            self.assertEqual(sha256(source).hexdigest(), row["sourceSha256"])
            self.assertEqual(bounds, tuple(row[k] for k in ("validFrom", "validUntil", "collectedAt")))
        self.assertEqual("empty", results["empty"]["status"])
        self.assertEqual("empty", results["ownerOnly"]["serviceTeams"]["status"])
        self.assertEqual("conflict", results["conflict"]["assetOwners"]["status"])
        self.assertEqual("reported", results["conflict"]["serviceTeams"]["status"])
        self.assertEqual("contact_gap", results["gap"]["assetOwners"]["reason"])
        self.assertEqual("late_contact", results["late"]["serviceTeams"]["reason"])
        self.assertEqual("unverified_call", results["mismatch"]["reason"])
        self.assertEqual("contact_scope_mismatch", results["build"]["reason"])
        self.assertEqual(dict(status="restricted", origin="synthetic"), results["restricted"])

    def test_selection_and_grants(self):
        data, kw = contact_sample()
        run, team = kw["service_assignments"][1]
        run, owner = kw["asset_owners"][0]

        def query(**patch):
            return query_downstream_contacts(data, **dict(kw, **patch))

        for field in ("organization", "environment", "deployment"):
            other = replace(run, **{field: "other"})
            self.assertEqual("contact_scope_mismatch", query(contact_execution=other)["reason"])
        for key in ("service_permissions", "target_grants", "asset_permissions"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), query(**{key: set()}))
        self.assertEqual("unverified_call", query(downstream_page=dict(kw["downstream_page"], count=True))["reason"])
        self.assertEqual("conflict", query(service_assignments=[
            (run, team), (run, replace(team, team="second"))])["serviceTeams"]["status"])
        self.assertEqual("empty", query(asset_owners=[
            (run, replace(owner, resource=("east", "queue", "other")))])["assetOwners"]["status"])
        self.assertEqual("late_contact", query(asset_owners=[
            (run, replace(owner, collected_at=13))])["assetOwners"]["reason"])
        self.assertEqual("contact_scope_mismatch", query(service_assignments=[
            (run, replace(team, request_build="old"))])["serviceTeams"]["reason"])
