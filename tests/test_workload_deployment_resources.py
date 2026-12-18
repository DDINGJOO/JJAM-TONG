import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class DeploymentResourcesTest(unittest.TestCase):
    old = ("vm", "west", "node", "1")
    new = ("vm", "west", "node", "2")
    pairs = {("blue", old), ("green", new)}

    def setUp(self):
        self.rows = [
            Link(Execution("org", "dev", "queue", "v", name, identity),
                 "observed", "watch", 1, 9, 4)
            for name in ("blue", "green") for identity in (self.old, self.new)
        ]

    def page(self, pairs=pairs, **options):
        return query_workload_page(iter(self.rows), organization="org", environment="dev",
                                   service="queue", valid_at=3, known_at=5, limit=1,
                                   grant_revision="r", deployment_resources=pairs, **options)

    def test_generation_and_cursor(self):
        first = self.page()
        self.assertEqual(first["evidence"], self.rows[:1])
        self.assertEqual(first["reason"], "query_limit")
        cursor = first["cursor"]
        self.assertEqual(self.page(frozenset(reversed(sorted(self.pairs))), cursor=cursor),
                         dict(status="match", reason=None, evidence=self.rows[3:], cursor=None))
        with self.assertRaises(ValueError):
            self.page(self.pairs | {("other", self.old)}, cursor=cursor)

    def test_platform_and_intersection(self):
        row = self.rows[0]
        pod = ("eks", "cluster", "id")
        other = ("kubernetes", "cluster", "id")
        self.rows = [replace(row, execution=replace(row.execution, resource=r)) for r in (pod, other)]
        self.assertEqual(self.page({("blue", other)})["evidence"], self.rows[1:])
        self.assertEqual(self.page({("blue", other)}, platform="eks")["reason"], "no_link")

    def test_grants_and_filters(self):
        self.assertEqual(self.page(execution_grants=[self.rows[1].execution])["status"], "restricted")
        self.assertEqual(self.page(execution_grants=[self.rows[3].execution])["evidence"], self.rows[3:])
        self.assertEqual(self.page(deployment_build_sources={("blue", "v", "watch")})["evidence"],
                         self.rows[:1])
        self.assertEqual(self.page(resource=self.old, deployment_builds={("green", "v")})["status"],
                         "unknown")

    def test_only_possible_gaps_count(self):
        row = self.rows[0]
        self.rows = [replace(row, execution=replace(row.execution, deployment=""))]
        self.assertEqual(self.page()["reason"], "incomplete_link")
        self.assertEqual(self.page(deployment_sources={("green", "watch")})["reason"], "no_link")
        self.rows = [replace(row, execution=replace(row.execution, resource=()))]
        self.assertEqual(self.page()["status"], "partial")
        self.assertEqual(self.page(resource=self.new)["status"], "unknown")

    def test_invalid(self):
        for pairs in (None, set(), list(self.pairs), {("blue", self.old[:-1])},
                      {("", self.old)}, {"ab"}, {("d", None)}):
            with self.assertRaises(ValueError):
                self.page(pairs)
