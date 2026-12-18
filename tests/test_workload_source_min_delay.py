import unittest
from dataclasses import replace
from types import MappingProxyType

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestDelayFloorTest(unittest.TestCase):
    def setUp(self):
        self.run = Execution("co", "test", "jobs", "v2", "west", ("vm", "pool", "n", "2"))
        self.links = [Link(self.run, "observed", "inventory", 1, 10, 3)]
        self.row = Request("same", 9, self.run.resource, "queue", 13)

    def read(self, rows, floors, **options):
        return query_workload_requests(
            rows, self.links, organization="co", environment="test", service="jobs",
            known_at=15, request_source_min_delay=floors, **options)

    def test_event_time_link_and_inclusive_floor(self):
        live = replace(self.row, source="live")
        other = replace(self.row, source="archive", collected_at=9)
        rows = [live, replace(self.row, collected_at=12), self.row, other]
        self.assertEqual(rows, [r["observation"] for r in self.read(rows, None)])
        result = self.read(rows, MappingProxyType({"queue": 4, "live": 5, "inventory": 6}))
        self.assertEqual([self.row, other], [r["observation"] for r in result])
        self.assertEqual([self.run, self.run], [r["execution"] for r in result])

    def test_intersection(self):
        rows = [self.row]
        self.assertEqual([], self.read(rows, {"queue": 0}, min_request_delay=5))
        self.assertEqual([], self.read(rows, {"queue": 4}, request_source_max_delay={"queue": 3}))
        self.assertEqual([], self.read(rows, {"queue": 4}, max_request_delay=3,
                                       request_source_max_delay={"queue": 6}))
        self.assertEqual("match", self.read(rows, {"queue": 4}, max_request_delay=4)[0]["status"])

    def test_unresolved_and_restricted_before_filter(self):
        self.links.append(replace(self.links[0], execution=replace(self.run, build="v1")))
        rows = [replace(self.row, collected_at=None), self.row]
        result = self.read(rows, {"queue": 5}, execution_grants=[self.run])
        self.assertEqual(["unknown", "partial"], [r["status"] for r in result])
        self.assertEqual([self.links[0]], result[1]["evidence"])
        denied = self.read([self.row], {"queue": 5}, execution_grants=[])[0]
        self.assertEqual("restricted", denied["status"])
        self.assertIsNone(denied["observation"])

    def test_bad_bounds(self):
        for bounds in ({}, [("x", 1)], {" ": 1}, {2: 1}, {"x": -1}, {"x": True}, {"x": 1.0}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                self.read([], bounds)
