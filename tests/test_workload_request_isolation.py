import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestIsolationTest(unittest.TestCase):
    def setUp(self):
        self.first = Execution("org", "test", "queue", "a", "d1", ("vm", "zone", "node", "1"))
        self.second = replace(self.first, resource=("vm", "zone", "node", "2"),
                              build="b", deployment="d2")
        self.link = Link(self.first, "observed", "inventory", 1, 10, 3)

    def read(self, extra):
        requests = [Request(str(i), 4, item.resource, "trace", 5)
                    for i, item in enumerate((self.first, self.second))]
        return query_workload_requests(requests, iter([extra, self.link]), organization="org",
                                       environment="test", service="queue", known_at=5)

    def test_missing_source_only_affects_its_generation(self):
        first, second = self.read(replace(self.link, execution=self.second, source=""))
        self.assertEqual(("match", self.first, [self.link]),
                         (first["status"], first["execution"], first["evidence"]))
        self.assertEqual(("partial", "incomplete_link", None, []),
                         (second["status"], second["reason"], second["execution"], second["evidence"]))

    def test_same_or_unidentified_resource_blocks_confirmation(self):
        for resource in (self.first.resource, ("vm", "zone", "node"), ()):
            target = replace(self.second, resource=resource)
            first, _ = self.read(replace(self.link, execution=target, source=""))
            self.assertEqual(("partial", None), (first["status"], first["execution"]))

    def test_unknown_identity_from_future_does_not_block(self):
        first, second = self.read(replace(self.link, execution=replace(self.second, resource=()),
                                          collected_at=6))
        self.assertEqual(("match", "no_link"), (first["status"], second["reason"]))
