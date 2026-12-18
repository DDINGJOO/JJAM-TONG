from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_asset_matrix_owners import matrix_owner_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_incident_peer_asset_matrix_owners, query_peer_matrix_execution_builds,
)
from jjamtong.tools.evidence_web.workload_evidence import Execution, Link


def matrix_execution_sample(matrix=None, neighbors=None, owners=None):
    data, kw = matrix_owner_sample(matrix, neighbors)
    if owners is None:
        owners = query_incident_peer_asset_matrix_owners(data, **kw)
    team = kw["team_claims"][0]
    run = Execution(team.organization, team.environment, team.service, "a"*64,
                    team.deployment, ("kubernetes", "east", "new-pod"))
    link = Link(run, "observed", "controller", 9, 11, 12)
    ctx = kw["synthetic"]
    kw.update(owners=owners, build_coverage="complete", synthetic=replace(ctx, links=ctx.links+(link,)),
              execution_grants=set(kw["execution_grants"]) | {run})
    return data, kw


class MatrixExecutionTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = matrix_execution_sample()
        self.ctx = self.kw["synthetic"]
        self.link = self.ctx.links[-1]
        self.run = self.link.execution

    def query(self, *links, **changes):
        ctx = replace(self.ctx, links=self.ctx.links[:-1] + links)
        return query_peer_matrix_execution_builds(self.data, **dict(self.kw, synthetic=ctx, **changes))

    def test_running_builds_and_sources(self):
        result = self.query(self.link)
        self.assertEqual("match", result["status"])
        self.assertEqual([self.run.build], result["observedBuilds"])
        self.assertNotEqual(result["requestBuildSha256"], self.run.build)
        self.assertEqual("unknown", result["usage"])
        self.assertEqual(sha256(b"controller").hexdigest(), result["evidence"][0]["sourceSha256"])
        other = replace(self.run, build="b"*64, resource=("vm", "lab", "id", "gen"))
        second = replace(self.link, execution=other)
        grants = self.kw["execution_grants"] | {other}
        both = self.query(second, self.link, execution_grants=grants)
        self.assertEqual(("multiple", [self.run.build, other.build]), (both["status"], both["observedBuilds"]))
        mixed = self.query(replace(second, kind="declared"), self.link, execution_grants=grants)
        self.assertEqual([self.run.build], mixed["observedBuilds"])
        self.assertEqual(result, self.query(second, self.link))

    def test_cutoffs_and_coverage(self):
        declared = self.query(replace(self.link, kind="declared"))
        self.assertEqual(("declaration_only", []), (declared["reason"], declared["observedBuilds"]))
        for change in (dict(collected_at=13), dict(valid_until=10), dict(valid_from=11, valid_until=15)):
            self.assertEqual("no_link", self.query(replace(self.link, **change))["reason"])
        self.assertEqual(dict(origin="synthetic", status="partial", reason="gap"),
                         self.query(self.link, build_coverage="unknown"))
        self.assertEqual("missing_scope", query_peer_matrix_execution_builds(self.data)["reason"])

    def test_replay_and_permissions(self):
        for change in (dict(environment="other"), dict(organization="other"),
                       dict(service="other"), dict(deployment="other")):
            elsewhere = replace(self.run, **change)
            grants = (self.kw["execution_grants"] - {self.run}) | {elsewhere}
            self.assertEqual(dict(origin="synthetic", status="restricted"),
                             self.query(replace(self.link, execution=elsewhere), execution_grants=grants))
        self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(self.link, team_grants=set()))
        row = dict(self.kw["row"], observed=1)
        for change in (dict(row=row), dict(owners=dict(self.kw["owners"], row=row))):
            result = self.query(self.link, **change)
            self.assertEqual("unknown", result["status"])
            self.assertNotIn("evidence", result)
