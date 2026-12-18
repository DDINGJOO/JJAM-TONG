import unittest
from dataclasses import replace

from tools.evidence_web.workload_evidence import Execution, Link, query_workload


class WorkloadTest(unittest.TestCase):
    def setUp(self):
        self.run = Execution("lab", "east", "audio", "b1", "d1", ("eks", "c1", "u1"))
        self.link = Link(self.run, "observed", "inventory", 2, 8, 6)

    def lookup(self, *links, run=None, at=5, known=6):
        return query_workload(links, run or self.run, valid_at=at, known_at=known)

    def test_scope_and_recreated_pod(self):
        for field in ("organization", "environment", "service", "deployment", "build"):
            other = replace(self.run, **{field: "other"})
            self.assertEqual([], self.lookup(self.link, run=other)["evidence"])
        for resource in (("eks", "c1", "u2"), ("eks", "c2", "u1"),
                         ("kubernetes", "c1", "u1")):
            other = replace(self.run, resource=resource)
            self.assertEqual("identity_mismatch", self.lookup(self.link, run=other)["reason"])
            link = replace(self.link, execution=other)
            result = self.lookup(self.link, link, run=other)
            self.assertEqual("match", result["status"])
            self.assertEqual([link], result["evidence"])

    def test_task_scope_and_generation(self):
        arn = "arn:aws:ecs:us-east-1:123456789012:task/cluster/a"
        resource = ("ecs", "123456789012", "us-east-1", arn)
        task = replace(self.run, resource=resource)
        link = replace(self.link, execution=task)
        self.assertEqual("match", self.lookup(link, run=task)["status"])
        for value in (arn + "2", arn.replace("east", "west"), arn.replace("123", "456"),
                      arn.replace("task/", "service/"), ""):
            other = replace(task, resource=resource[:3] + (value,))
            self.assertEqual("unknown", self.lookup(link, run=other)["status"])
            if value != arn + "2":
                self.assertEqual("execution_identity", self.lookup(run=other)["reason"])

    def test_time_and_provenance(self):
        self.assertEqual("match", self.lookup(self.link, at=2)["status"])
        self.assertEqual("no_link", self.lookup(self.link, at=8)["reason"])
        self.assertEqual("no_link", self.lookup(self.link, known=5)["reason"])
        declaration = replace(self.link, kind="declared")
        self.assertEqual("declaration_only", self.lookup(declaration)["reason"])
        self.assertEqual([declaration, self.link],
                         self.lookup(declaration, self.link)["evidence"])

    def test_incomplete(self):
        self.assertEqual("no_link", self.lookup()["reason"])
        for field, value in (("source", " "), ("collected_at", None), ("valid_until", 2),
                             ("execution", replace(self.run, build=""))):
            self.assertEqual("partial", self.lookup(replace(self.link, **{field: value}))["status"])
        with self.assertRaises(ValueError):
            self.lookup(at=True)
