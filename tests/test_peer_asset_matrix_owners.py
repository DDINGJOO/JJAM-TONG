from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_asset_neighbors import peer_asset_neighbor_sample
from jjamtong.tools.evidence_web.flow_join import (
    DeploymentTeamClaim, query_incident_peer_asset_matrix_owners,
    query_incident_peer_asset_neighbors, query_incident_peer_asset_source_matrix,
)


def matrix_owner_sample(matrix=None, neighbors=None):
    data, kw = peer_asset_neighbor_sample()
    if neighbors is None:
        neighbors = query_incident_peer_asset_neighbors(data, **kw)
    kw.update(neighbors=neighbors)
    if matrix is None:
        matrix = query_incident_peer_asset_source_matrix(data, **kw)
    link = kw["synthetic"].claims[-1]
    scope = (link.organization, link.environment, link.service, link.deployment, matrix["buildSha256"])
    claim = DeploymentTeamClaim(*scope, "dispatch", "roster", 10, 11, 12)
    return data, dict(kw, matrix=matrix, row=matrix["rows"][0], team_grants={scope},
                      team_claims=(claim, replace(claim, source="on-call")))


class MatrixOwnersTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = matrix_owner_sample()
        self.claim, self.other = self.kw["team_claims"]

    def query(self, **changes):
        return query_incident_peer_asset_matrix_owners(self.data, **dict(self.kw, **changes))

    def test_multiple_sources_and_conflicting_assignments(self):
        result = self.query()
        self.assertEqual("reported", result["status"])
        self.assertEqual(self.kw["row"], result["row"])
        self.assertEqual(result, self.query(team_claims=(self.other, self.claim, self.other)))
        self.assertEqual({sha256(v).hexdigest() for v in (b"roster", b"on-call")},
                         {c["sourceSha256"] for c in result["deploymentTeams"]})
        self.assertEqual({sha256(b"dispatch").hexdigest()},
                         {c["teamSha256"] for c in result["deploymentTeams"]})
        self.assertNotIn("dispatch", str(result))
        conflict = self.query(team_claims=(self.claim, replace(self.other, team="billing")))
        self.assertEqual("conflict", conflict["status"])
        self.assertEqual(2, len(conflict["deploymentTeams"]))

    def test_asset_owner_is_not_a_deployment_team(self):
        absent = self.query(team_claims=())
        self.assertEqual(dict(origin="synthetic", status="unknown", reason="missing_team_at_cutoff"),
                         absent)
        for change in (dict(organization="elsewhere"), dict(environment="other"),
                       dict(service="new"), dict(deployment="canary"), dict(request_build="f"*64),
                       dict(valid_until=10, valid_from=8), dict(valid_from=11, valid_until=15),
                       dict(collected_at=13)):
            wrong = replace(self.claim, team="elsewhere", **change)
            self.assertEqual(absent, self.query(team_claims=(wrong,)))
            self.assertEqual(self.query(), self.query(team_claims=(wrong, self.other, self.claim)))
        self.assertEqual("missing_scope", query_incident_peer_asset_matrix_owners(self.data)["reason"])

    def test_replay_row_and_grants(self):
        for key in ("team_grants", "asset_grants", "execution_grants", "request_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**{key: set()}))
        row = self.kw["row"]
        matrix = self.kw["matrix"]
        for changes in (dict(row=dict(row, observed=1)), dict(row=dict(row, intervals=[])),
                        dict(matrix=dict(matrix, buildSha256="f"*64)),
                        dict(matrix=dict(matrix, count=True)),
                        dict(matrix=dict(matrix, rows=[dict(row, deploymentSha256="1"*64)]))):
            self.assertEqual(dict(origin="synthetic", status="unknown", reason="unverified_matrix_row"),
                             self.query(**changes))

    def test_incomplete_or_excessive_evidence(self):
        self.assertEqual("invalid_team_claim", self.query(team_claims=(replace(self.claim, team=""),))["reason"])
        claims = tuple(replace(self.claim, source=str(i)) for i in range(51))
        self.assertEqual(dict(origin="synthetic", status="partial", reason="claim_limit"),
                         self.query(team_claims=claims))
