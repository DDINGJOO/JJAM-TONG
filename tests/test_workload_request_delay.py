import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestDelayTest(unittest.TestCase):
    def setUp(self):
        self.first = Execution("org", "lab", "mail", "a", "east", ("vm", "pool", "host", "1"))
        self.second = replace(self.first, build="b", resource=("vm", "pool", "host", "2"))
        self.links = [Link(self.first, "observed", "log", 1, 6, 3),
                      Link(self.second, "observed", "log", 6, 15, 7)]
        self.old = Request("same", 4, self.first.resource, "feed", 10)
        self.new = Request("same", 8, self.second.resource, "feed", 10)

    def read(self, rows, **options):
        return query_workload_requests(iter(rows), self.links, organization="org",
                                       environment="lab", service="mail", known_at=10, **options)

    def test_same_collection_different_generations(self):
        rows = [self.new, self.old]
        self.assertEqual([self.second, self.first],
                         [r["execution"] for r in self.read(rows, min_request_delay=2)])
        result = self.read(rows, min_request_delay=6)
        self.assertEqual([self.first], [r["execution"] for r in result])
        self.assertEqual([self.links[0]], result[0]["evidence"])
        self.assertEqual([], self.read(rows, min_request_delay=7))

    def test_intersection_and_zero(self):
        rows = [replace(self.old, collected_at=9), self.new, self.old]
        selected = self.read(rows, min_request_delay=5, request_collected_since=9)
        self.assertEqual([self.old], [r["observation"] for r in selected])
        instant = [replace(self.new, collected_at=8)]
        self.assertEqual(self.read(instant), self.read(instant, min_request_delay=0))
        self.assertEqual([], self.read(instant, min_request_delay=1))

    def test_unavailable_times_and_restricted_execution(self):
        rows = [replace(self.old, collected_at=t) for t in (None, True, 3, 11)] + [self.new]
        result = self.read(rows, min_request_delay=9, execution_grants=[self.first])
        self.assertEqual(["unknown"] * 4 + ["restricted"], [r["status"] for r in result])
        self.assertTrue(all(r["observation"] is None for r in result))

    def test_shared_resource_does_not_hide_a_restricted_link(self):
        other = replace(self.first, build="other")
        self.links.append(replace(self.links[0], execution=other))
        result = self.read([self.old], execution_grants=[self.first], min_request_delay=7)
        self.assertEqual("partial", result[0]["status"])
        self.assertEqual("execution_scope", result[0]["reason"])
        self.assertEqual([self.links[0]], result[0]["evidence"])

    def test_invalid_delay(self):
        for value in (-1, False, True, "2", 2.0):
            with self.assertRaises(ValueError):
                self.read([], min_request_delay=value)
