import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class DeploymentTriplesTest(unittest.TestCase):
    keys = {("canary", "a", "watch"), ("canary", "b", "sync")}

    def setUp(self):
        self.rows = [
            Link(Execution("org", "dev", "mail", build, "canary", ("eks", "c", build)),
                 "observed", source, 1, 9, 4)
            for build in ("a", "b") for source in ("watch", "sync")
        ]

    def page(self, keys=keys, **filters):
        return query_workload_page(iter(self.rows), organization="org", environment="dev",
                                   service="mail", valid_at=3, known_at=5, limit=1,
                                   grant_revision="r", deployment_build_sources=keys, **filters)

    def test_cursor_binds_even_unobserved_combinations(self):
        first = self.page()
        self.assertEqual(first["evidence"], self.rows[:1])
        self.assertEqual(first["reason"], "query_limit")
        cursor = first["cursor"]
        self.assertEqual(self.page(frozenset(reversed(sorted(self.keys))), cursor=cursor),
                         dict(status="match", reason=None, evidence=self.rows[3:], cursor=None))
        with self.assertRaises(ValueError):
            self.page(self.keys | {("stable", "a", "watch")}, cursor=cursor)

    def test_intersection_and_grants(self):
        self.assertEqual(self.page(deployment_sources={("canary", "sync")})["evidence"], self.rows[3:])
        self.assertEqual(self.page(deployment_builds={("canary", "a")}, source="sync")["reason"],
                         "no_link")
        grants = [self.rows[0].execution]
        self.assertEqual(self.page(execution_grants=grants),
                         dict(status="match", reason=None, evidence=self.rows[:1], cursor=None))
        self.assertEqual(self.page(execution_grants=grants, source="sync"),
                         dict(status="restricted", reason="execution_scope", evidence=[], cursor=None))

    def test_only_possible_gaps_count(self):
        row = self.rows[1]
        self.rows = [replace(row, execution=replace(row.execution, deployment=""))]
        self.assertEqual(self.page()["status"], "unknown")
        self.assertEqual(self.page(self.keys | {("other", "a", "sync")})["reason"], "incomplete_link")
        self.rows = [replace(row, source=None)]
        self.assertEqual(self.page()["status"], "partial")
        self.assertEqual(self.page(source="sync")["reason"], "no_link")

    def test_invalid(self):
        for keys in (None, set(), list(self.keys), {"abc"}, {("d", "a")}, {("d", 1, "s")},
                     {("d", "a", " ")}):
            with self.assertRaises(ValueError):
                self.page(keys)
