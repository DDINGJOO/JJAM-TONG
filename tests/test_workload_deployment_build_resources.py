import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class DeploymentBuildResourcesTest(unittest.TestCase):
    old = ("vm", "west", "node", "1")
    new = ("vm", "west", "node", "2")
    targets = {("d1", "b1", new), ("d1", "b2", old), ("d2", "b1", old)}

    def row(self, deployment, build, resource):
        return Link(Execution("o", "dev", "jobs", build, deployment, resource),
                    "observed", "watch", 1, 10, 4)

    def page(self, rows, targets=targets, limit=5, **kwargs):
        return query_workload_page(rows, organization="o", environment="dev", service="jobs",
                                   valid_at=3, known_at=5, grant_revision="r", limit=limit,
                                   deployment_build_resources=targets, **kwargs)

    def test_pairwise_match_is_insufficient(self):
        rows = [self.row(*key) for key in sorted(self.targets)]
        crossed = self.row("d1", "b1", self.old)
        page = self.page([crossed, *rows], deployment_builds={(d, b) for d, b, r in self.targets},
                         deployment_resources={(d, r) for d, b, r in self.targets},
                         build_resources={(b, r) for d, b, r in self.targets})
        self.assertEqual((page["status"], page["evidence"]), ("match", rows))
        self.assertEqual(self.page([crossed])["reason"], "no_link")
        self.assertEqual(self.page(rows, platform="eks")["status"], "unknown")

    def test_grants_and_source(self):
        pod = ("eks", "east", "uid")
        row = self.row("blue", "a", pod)
        targets = self.targets | {("blue", "a", pod)}
        hidden = self.row("d1", "b1", self.new)
        self.assertEqual(self.page([hidden, row], targets, execution_grants={row.execution},
                                   deployment_build_sources={("blue", "a", "watch")})["evidence"], [row])
        self.assertEqual(self.page([row], execution_grants={row.execution})["status"], "restricted")

    def test_gap_requires_one_possible_target(self):
        gap = self.row("", "b1", self.old)
        self.assertEqual(self.page([gap])["status"], "partial")
        self.assertEqual(self.page([gap], deployment_build_sources={
            ("d1", "b1", "watch"), ("d2", "b1", "other")})["status"], "unknown")
        missing = replace(gap, execution=replace(gap.execution, resource=()))
        self.assertEqual(self.page([missing], deployment="d1")["status"], "partial")

    def test_cursor_and_validation(self):
        rows = [self.row(*key) for key in sorted(self.targets)]
        cursor = self.page(rows, limit=1)["cursor"]
        self.assertEqual(self.page(rows, frozenset(self.targets), limit=1,
                                   cursor=cursor)["evidence"], rows[1:2])
        with self.assertRaises(ValueError):
            self.page(rows, self.targets | {("other", "b", self.old)}, limit=1, cursor=cursor)
        for bad in (None, set(), list(self.targets), {("d", "b")}, {("d", " ", self.old)},
                    {("d", "b", self.old[:-1])}):
            with self.assertRaises(ValueError):
                self.page([], bad)
