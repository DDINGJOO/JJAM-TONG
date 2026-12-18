from dataclasses import replace
import json
import unittest

from tests.test_cut_retry_component_target_owners import digest, owner_inputs
from jjamtong.tools.evidence_web.flow_join import (
    RetryDeploymentOwner, _access_owner, query_cut_retry_component_target_owners,
    query_cut_retry_component_target_teams,
)


def team_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_retry_component_targets": evidence["componentDependencyCutRetryComponentTargets"]})
    data, kw = owner_inputs(previous)
    page = (query_cut_retry_component_target_owners(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_retry_component_target_owners"]["converging"])
    first, second = kw["retry_pair"]
    rows = [RetryDeploymentOwner(first.execution, "east", "release", 10, 14, 12),
            RetryDeploymentOwner(second.execution, "north", "registry", 14, 18, 15)]
    return data, dict(kw, component_owners_page=page, deployment_owners=rows,
                      deployment_owner_grants={first.execution, second.execution},
                      deployment_owner_coverage="complete")


def sample(evidence=None):
    data, kw = team_inputs(evidence)
    a, b = kw["deployment_owners"]

    def query(**patch):
        return query_cut_retry_component_target_teams(data, **dict(kw, **patch))

    return dict(actual=query_cut_retry_component_target_teams(data), converging=query(),
                unregistered=query(deployment_owners=[a]), gap=query(deployment_owner_coverage="partial"),
                restricted=query(deployment_owner_grants={a.execution}), mismatch=query(component_owners_page={}),
                late=query(deployment_owners=[a, replace(b, known_at=16)]),
                conflict=query(deployment_owners=[a, b, replace(b, team="south")]))


class TargetTeamsTest(unittest.TestCase):
    def test_roles(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["converging"]
        self.assertEqual("complete", page["status"])
        for side, relation, service, asset, source, known, ref, call in (
                ("prior", "same_team", "east", "east", "release", 12, "x", "a"),
                ("following", "different_teams", "north", "west", "registry", 15, "y", "b")):
            row, = page[side]["teams"]
            self.assertEqual(relation, row["relation"])
            self.assertEqual(digest(call), row["callReferenceSha256"])
            self.assertEqual(digest(ref), row["assetOwner"]["accessReferenceSha256"])
            self.assertEqual(digest(asset), row["assetOwner"]["teamSha256"])
            self.assertEqual(digest(service), row["deploymentOwner"]["teamSha256"])
            claim, = row["deploymentOwner"]["claims"]
            self.assertEqual((digest(source), known), (claim["sourceSha256"], claim["knownAt"]))
        missing, = result["unregistered"]["following"]["teams"]
        self.assertEqual("unknown", missing["relation"])
        self.assertEqual({"status": "unregistered"}, missing["deploymentOwner"])
        for key, status in (("gap", "partial"), ("late", "partial"), ("restricted", "restricted"),
                            ("mismatch", "unknown"), ("conflict", "conflict")):
            self.assertEqual(status, result[key]["status"])
            self.assertNotIn("prior", result[key])

    def test_execution_scope(self):
        data, kw = team_inputs()
        a, b = kw["deployment_owners"]

        def query(**patch):
            return query_cut_retry_component_target_teams(data, **dict(kw, **patch))

        page = query()
        self.assertEqual(digest(json.dumps(kw["component_owners_page"], sort_keys=True)),
                         page["componentOwnersSha256"])
        self.assertEqual(page, query(deployment_owners=[b, a, a]))
        for side, request in zip(("prior", "following"), kw["retry_pair"]):
            self.assertEqual(digest(request.request.request_id), page[side]["requestReferenceSha256"])
            self.assertEqual(digest(request.execution.build), page[side]["buildIdentitySha256"])
            self.assertEqual(digest(request.execution.deployment), page[side]["deploymentSha256"])
        for patch in (dict(organization="elsewhere"), dict(environment="test"), dict(service="other"),
                      dict(build="foreign"), dict(deployment="later"), dict(resource=("new", "generation"))):
            changed = replace(a, execution=replace(a.execution, **patch))
            self.assertEqual("deployment_owner_scope_mismatch", query(deployment_owners=[changed, b])["reason"])
        for permission in ("target_owner_grants", "component_call_grants", "retry_execution_grants"):
            self.assertEqual("restricted", query(**{permission: set()})["status"])
        crossing = replace(kw["component_accesses"][0], ended_at=15)
        self.assertEqual("owner_boundary_during_access", _access_owner(
            crossing, [a, replace(a, valid_from=14, valid_until=16, team="west")], 15, "deployment")["reason"])
