import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class VirtualMachineRequests(unittest.TestCase):
    vm = ("vm", "site-a", "node", "gen-2")

    def link(self, resource, deployment="rollout"):
        execution = Execution("lab", "west", "queue", "build", deployment, resource)
        return Link(execution, "observed", "inventory", 1, 10, 4)

    def read(self, resources, links):
        requests = [Request(str(i), 5, resource, "trace", 6)
                    for i, resource in enumerate(resources)]
        return query_workload_requests(requests, links, organization="lab",
                                       environment="west", service="queue", known_at=7)

    def test_shared_name_and_build(self):
        old = self.vm[:-1] + ("gen-1",)
        pod = ("kubernetes", "cluster", "node")
        resources = [self.vm, old, pod]
        links = [self.link(resource, str(i)) for i, resource in enumerate(resources)]
        rows = self.read(resources, reversed(links))
        self.assertEqual([link.execution for link in links], [r["execution"] for r in rows])
        self.assertEqual(["not_applicable", "not_applicable", "observed"],
                         [r["pod_relation"] for r in rows])

    def test_no_fallback_to_name_or_other_provider(self):
        others = [("vm", "site-b", "node", "gen-2"), ("vm", "site-a", "other", "gen-2"),
                  self.vm[:-1] + ("gen-1",)]
        for row in self.read(others, [self.link(self.vm)]):
            self.assertEqual(("no_link", [], "unknown"),
                             (row["reason"], row["evidence"], row["pod_relation"]))

    def test_incomplete_or_unconfirmed_is_not_not_applicable(self):
        valid = self.link(self.vm)
        for resource, links, status in [
            (self.vm[:-1], [valid], "unknown"),
            (self.vm, [valid, self.link(self.vm[:-1] + (" ",))], "partial"),
            (self.vm, [replace(valid, kind="declared")], "unknown"),
            (self.vm, [valid, self.link(self.vm, "other")], "conflict"),
        ]:
            row, = self.read([resource], links)
            self.assertEqual((status, None, "unknown"),
                             (row["status"], row["execution"], row["pod_relation"]))
