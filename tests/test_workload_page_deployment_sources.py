import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class DeploymentSourcesTest(unittest.TestCase):
    pairs = {("blue", "inventory"), ("green", "watch")}

    def setUp(self):
        self.rows = [
            Link(Execution("org", "dev", "store", "v2", name, ("kubernetes", "c", name)),
                 "observed", source, 2, 9, 5)
            for name in ("blue", "green") for source in ("inventory", "watch")
        ]

    def page(self, pairs=pairs, **options):
        return query_workload_page(iter(self.rows), organization="org", environment="dev",
                                   service="store", valid_at=4, known_at=6, grant_revision="g",
                                   limit=1, deployment_sources=pairs, **options)

    def test_page_and_continuation(self):
        first = self.page()
        self.assertEqual(first["reason"], "query_limit")
        self.assertEqual(first["evidence"], self.rows[:1])
        cursor = first["cursor"]
        self.assertEqual(self.page(frozenset(reversed(sorted(self.pairs))), cursor=cursor),
                         dict(status="match", evidence=self.rows[3:], reason=None, cursor=None))
        with self.assertRaises(ValueError):
            self.page(self.pairs | {("extra", "watch")}, cursor=cursor)

    def test_scope_and_grants(self):
        self.assertEqual(self.page(source="watch")["evidence"], self.rows[3:])
        self.assertEqual(self.page(deployment="blue", source="watch")["reason"], "no_link")
        self.assertEqual(self.page(deployment_builds={("blue", "v2")})["evidence"], self.rows[:1])
        grants = [self.rows[0].execution]
        self.assertEqual(self.page(execution_grants=grants)["evidence"], self.rows[:1])
        self.assertEqual(self.page(source="watch", execution_grants=grants),
                         dict(status="restricted", reason="execution_scope", evidence=[], cursor=None))

    def test_missing_identifiers_require_a_common_deployment(self):
        row = self.rows[0]
        self.rows = [replace(row, source=None)]
        self.assertEqual(self.page(), dict(status="partial", reason="incomplete_link",
                                           evidence=[], cursor=None))
        self.assertEqual(self.page(source="watch")["status"], "unknown")
        self.rows = [replace(row, execution=replace(row.execution, deployment=""))]
        self.assertEqual(self.page(deployment_builds={("green", "v2")})["reason"], "no_link")
        self.assertEqual(self.page(deployment_builds={("blue", "v2")})["reason"], "incomplete_link")

    def test_invalid(self):
        for value in (None, set(), list(self.pairs), {"ab"}, {("x",)}, {("x", " ")}, {(1, "x")}):
            with self.assertRaises(ValueError):
                self.page(value)
