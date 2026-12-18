import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class BuildResourcesTest(unittest.TestCase):
    old = ("vm", "west", "node", "1")
    new = ("vm", "west", "node", "2")
    pod = ("eks", "east", "uid")
    pairs = {("a", old), ("b", new), ("a", pod)}

    def setUp(self):
        self.rows = [
            Link(Execution("org", "dev", "jobs", version, name, identity),
                 "observed", "watch", 1, 8, 3)
            for version, name in (("a", "blue"), ("b", "blue"), ("a", "green"))
            for identity in (self.old, self.new, self.pod)
        ]

    def page(self, pairs=pairs, **options):
        return query_workload_page(iter(self.rows), organization="org", environment="dev",
                                   service="jobs", valid_at=3, known_at=5, limit=3,
                                   grant_revision="r", build_resources=pairs, **options)

    def test_generation_and_pages(self):
        first = self.page()
        self.assertEqual(first["reason"], "query_limit")
        self.assertEqual(first["evidence"], [self.rows[i] for i in (0, 2, 4)])
        last = self.page(frozenset(self.pairs), cursor=first["cursor"])
        self.assertEqual(last, dict(status="match", reason=None, cursor=None,
                                    evidence=[self.rows[6], self.rows[8]]))
        with self.assertRaises(ValueError):
            self.page(self.pairs | {("unused", self.new)}, cursor=first["cursor"])

    def test_scope_and_filters(self):
        self.assertEqual(self.page(execution_grants=[self.rows[1].execution])["status"], "restricted")
        self.assertEqual(self.page(execution_grants=[self.rows[4].execution])["evidence"], [self.rows[4]])
        self.assertEqual(self.page(platform="eks", deployment="green")["evidence"], [self.rows[8]])
        self.assertEqual(self.page(build="b", resource=self.old)["reason"], "no_link")

    def test_incomplete_requires_one_feasible_combination(self):
        row = self.rows[0]
        for values in (dict(resource=()), dict(build=""), dict(deployment=""),
                       dict(build="", resource=(), deployment="")):
            self.rows = [replace(row, execution=replace(row.execution, **values))]
            self.assertEqual(self.page()["reason"], "incomplete_link")
            self.assertEqual(self.page(deployment_resources={("blue", self.new)},
                                       deployment_build_sources={("blue", "a", "watch")})["reason"],
                             "no_link")

    def test_invalid(self):
        for pairs in (None, set(), list(self.pairs), {("a", self.old[:-1])},
                      {(" ", self.pod)}, {"ab"}, {("b", None)}):
            with self.assertRaises(ValueError):
                self.page(pairs)
