import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class ResourcePageTest(unittest.TestCase):
    def setUp(self):
        self.pod = ("kubernetes", "cluster-a", "uid")
        self.old = ("kubernetes", "cluster-a", "old")
        self.other = ("kubernetes", "cluster-b", "uid")

    def link(self, resource, source="inventory"):
        execution = Execution("lab", "east", "queue", "b1", "rollout", resource)
        return Link(execution, "observed", source, 1, 8, 3)

    def page(self, rows, **options):
        return query_workload_page(iter(rows), organization="lab", environment="east",
                                   service="queue", build="b1", deployment="rollout",
                                   valid_at=2, known_at=3, grant_revision="r", limit=1, **options)

    def test_identity_before_limit_and_cursor_binding(self):
        rows = [self.link(self.old), self.link(self.other), self.link(self.pod),
                self.link(self.old, "watch"), self.link(self.pod, "watch")]
        self.assertEqual(self.page(rows)["evidence"], rows[:1])
        first = self.page(rows, resource=self.pod)
        self.assertEqual(first["evidence"], [rows[2]])
        self.assertEqual(first["reason"], "query_limit")
        cursor = first["cursor"]
        self.assertEqual(self.page(rows, resource=self.pod, cursor=cursor),
                         dict(status="match", reason=None, evidence=[rows[4]], cursor=None))
        for options in ({}, {"resource": self.old}):
            with self.assertRaises(ValueError):
                self.page(rows, cursor=cursor, **options)

    def test_grants_must_cover_same_execution(self):
        rows = [self.link(self.pod), self.link(self.pod, "watch")]
        current = rows[0].execution
        grants = [self.link(self.other).execution, replace(current, build="b2")]
        cursor = self.page(rows, resource=self.pod, execution_grants=grants + [current])["cursor"]
        self.assertEqual(self.page(rows, resource=self.pod, execution_grants=grants),
                         dict(status="restricted", reason="execution_scope", evidence=[], cursor=None))
        with self.assertRaises(ValueError):
            self.page(rows, resource=self.pod, execution_grants=grants, cursor=cursor)

    def test_unknown_identity_and_generation(self):
        vm = ("vm", "zone", "instance", "2")
        rows = [self.link(vm[:-1] + ("1",))]
        self.assertEqual(self.page(rows, resource=vm)["status"], "unknown")
        rows.extend([self.link(vm), self.link(vm[:-1])])
        self.assertEqual(self.page(rows, resource=vm),
                         dict(status="partial", reason="incomplete_link", evidence=[rows[1]], cursor=None))
        for invalid in (None, (), vm[:-1], ("eks", "cluster", " ")):
            with self.assertRaises(ValueError):
                self.page(rows, resource=invalid)
