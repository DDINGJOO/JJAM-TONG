import unittest
from dataclasses import replace
from types import MappingProxyType

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class SourceDelayTest(unittest.TestCase):
    def setUp(self):
        self.a = Execution("org", "qa", "relay", "a", "east", ("vm", "pool", "x", "1"))
        self.b = replace(self.a, build="b", deployment="west", resource=("vm", "pool", "y", "1"))
        self.links = [Link(run, "observed", "inventory", 1, 20, 3) for run in (self.a, self.b)]
        self.live = Request("r", 8, self.a.resource, "live", 8)
        self.batch = Request("r", 8, self.b.resource, "batch", 12)

    def read(self, rows, caps, **kwargs):
        return query_workload_requests(rows, self.links, organization="org", environment="qa",
                                       service="relay", known_at=14, request_source_max_delay=caps,
                                       **kwargs)

    def test_same_event_different_sources_and_executions(self):
        rows = [replace(self.batch, source="live"), self.live, self.batch,
                replace(self.batch, collected_at=13)]
        self.assertEqual(rows, [r["observation"] for r in self.read(rows, None)])
        result = self.read(rows, MappingProxyType({"live": 0, "batch": 4, "inventory": 0}))
        self.assertEqual([self.live, self.batch], [r["observation"] for r in result])
        self.assertEqual([self.a, self.b], [r["execution"] for r in result])

    def test_intersection_and_unspecified_source(self):
        other = replace(self.batch, source="other")
        rows = [self.live, self.batch, other]
        result = self.read(rows, {"live": 0, "batch": 3}, min_request_delay=2)
        self.assertEqual([other], [r["observation"] for r in result])
        self.assertEqual([], self.read(rows, {"batch": 6}, min_request_delay=1, max_request_delay=3))

    def test_preserve_restrictions_and_unknown_time(self):
        self.links.append(replace(self.links[1], execution=replace(self.b, build="hidden")))
        rows = [replace(self.batch, collected_at=None), replace(self.batch, resource=self.a.resource),
                self.batch]
        result = self.read(rows, {"batch": 0}, execution_grants=[self.b])
        self.assertEqual(["unknown", "restricted", "partial"], [r["status"] for r in result])
        self.assertIsNone(result[1]["observation"])
        self.assertEqual([self.links[1]], result[2]["evidence"])

    def test_invalid_mapping(self):
        for caps in ({}, [("x", 1)], {" ": 1}, {2: 0}, {"x": -1}, {"x": True}, {"x": 1.0}):
            with self.subTest(caps=caps), self.assertRaises(ValueError):
                self.read([], caps)
