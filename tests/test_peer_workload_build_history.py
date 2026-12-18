from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_matrix_execution_builds import matrix_execution_sample
from jjamtong.tools.evidence_web.flow_join import query_peer_matrix_execution_builds, query_peer_workload_build_history


def history_sample(matrix=None, neighbors=None, teams=None, builds=None):
    data, kw = matrix_execution_sample(matrix, neighbors, teams)
    if builds is None:
        builds = query_peer_matrix_execution_builds(data, **kw)
    ctx = kw["synthetic"]
    link = ctx.links[-1]
    old = replace(link.execution, build="b"*64)
    before = replace(link, execution=old, valid_from=6, valid_until=9, source="scheduler")
    kw.update(builds=builds, observation=builds["evidence"][0], start=7, end=12,
              synthetic=replace(ctx, links=ctx.links+(before,)),
              history_coverage="complete", execution_grants=kw["execution_grants"] | {old})
    return data, kw


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = history_sample()
        self.ctx = self.kw["synthetic"]
        self.old = self.ctx.links[-1]

    def query(self, **changes):
        return query_peer_workload_build_history(self.data, **dict(self.kw, **changes))

    def with_old(self, **changes):
        old = replace(self.old, **changes)
        return self.query(synthetic=replace(self.ctx, links=self.ctx.links[:-1]+(old,)),
                          execution_grants=self.kw["execution_grants"] | {old.execution})

    def test_window(self):
        result = self.query()
        self.assertEqual(["observed", "replacement", "unobserved"],
                         [s["state"] for s in result["segments"]])
        self.assertEqual(7, result["evidence"][0]["validFrom"])
        self.assertEqual(sha256(b"scheduler").hexdigest(), result["evidence"][0]["sourceSha256"])
        both = self.with_old(valid_until=10)["segments"][1]
        self.assertEqual(("overlap", ["a"*64, "b"*64]), (both["state"], both["observedBuilds"]))
        gap = self.with_old(valid_until=8)
        self.assertNotIn("replacement", [s["state"] for s in gap["segments"]])
        self.assertEqual("declaration_only", self.with_old(kind="declared")["segments"][0]["state"])
        self.assertEqual("unobserved", self.with_old(collected_at=13)["segments"][0]["state"])
        self.assertEqual("gap", self.query(history_coverage="unknown")["reason"])
        self.assertEqual("no_link", self.query(start=11)["reason"])
        self.assertEqual("invalid_window", self.query(end=7)["reason"])

    def test_scope(self):
        for changes in (dict(resource=("kubernetes", "east", "other-uid")), dict(environment="prod2"),
                        dict(service="other"), dict(deployment="other"), dict(organization="other")):
            other = replace(self.old.execution, **changes)
            self.assertEqual(1, len(self.with_old(execution=other)["evidence"]))
        grants = self.kw["execution_grants"] - {self.old.execution}
        self.assertEqual(1, len(self.query(execution_grants=grants)["evidence"]))
        self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(team_grants=set()))
        for changes in (dict(observation=dict(self.kw["observation"], validFrom=8)),
                        dict(builds=dict(self.kw["builds"], knownAt=13)),
                        dict(row=dict(self.kw["row"], observed=1))):
            result = self.query(**changes)
            self.assertEqual("unknown", result["status"])
            self.assertNotIn("evidence", result)
        self.assertEqual("missing_scope", query_peer_workload_build_history(self.data)["reason"])
