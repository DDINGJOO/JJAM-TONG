import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class SourceResourcesTest(unittest.TestCase):
    old = ("vm", "west", "batch", "1")
    new = ("vm", "west", "batch", "2")
    pod = ("kubernetes", "private", "uid")
    pairs = {("inventory", old), ("watch", new), ("watch", pod)}

    def setUp(self):
        self.rows = [Link(Execution("org", "prod", "jobs", "v", "blue", resource),
                          "observed", source, 1, 9, 2)
                     for source in ("watch", "inventory")
                     for resource in (self.old, self.new, self.pod)]

    def page(self, pairs=pairs, **options):
        return query_workload_page(iter(self.rows), organization="org", environment="prod",
                                   service="jobs", valid_at=3, known_at=4, limit=2,
                                   grant_revision="g", source_resources=pairs, **options)

    def test_pairs_before_limit_and_cursor_binding(self):
        first = self.page()
        self.assertEqual(first["evidence"], self.rows[1:3])
        self.assertEqual(first["reason"], "query_limit")
        last = self.page(frozenset(self.pairs), cursor=first["cursor"])
        self.assertEqual(last["evidence"], [self.rows[3]])
        self.assertEqual(last["status"], "match")
        with self.assertRaises(ValueError):
            self.page(self.pairs | {("unused", self.old)}, cursor=first["cursor"])

    def test_grant_needs_compatible_source(self):
        grant = [self.rows[0].execution]
        self.assertEqual(self.page(execution_grants=grant)["evidence"], [self.rows[3]])
        self.assertEqual(self.page(execution_grants=grant,
                                   deployment_sources={("blue", "watch")})["status"], "restricted")
        self.assertEqual(self.page(source="inventory", platform="kubernetes")["reason"], "no_link")

    def test_gap_requires_one_joint_solution(self):
        row = self.rows[0]
        for source, resource in [("", self.old), ("inventory", ()), ("", ())]:
            self.rows = [replace(row, source=source, execution=replace(row.execution, resource=resource))]
            self.assertEqual(self.page()["reason"], "incomplete_link")
            self.assertEqual(self.page(deployment_build_sources={("blue", "v", "watch")},
                                       build_resources={("v", self.old)})["reason"], "no_link")

    def test_invalid_pairs(self):
        for values in [None, set(), list(self.pairs), {(" ", self.old)}, {("watch", self.new[:-1])}]:
            with self.assertRaises(ValueError):
                self.page(values)
