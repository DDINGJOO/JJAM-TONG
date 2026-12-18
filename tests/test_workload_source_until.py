import unittest
from dataclasses import replace
from types import MappingProxyType

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestSourceUntilTest(unittest.TestCase):
    def setUp(self):
        self.run = Execution("org", "qa", "mail", "r2", "canary", ("vm", "pool", "a", "3"))
        self.link = Link(self.run, "observed", "inventory", 1, 15, 10)
        self.row = Request("q", 4, self.run.resource, "gateway", 8)

    def read(self, rows, until, **options):
        return query_workload_requests(rows, [self.link], organization="org", environment="qa",
                                       service="mail", known_at=10, request_source_until=until,
                                       **options)

    def test_independent_bounds_preserve_later_link(self):
        other = replace(self.row, source="mirror")
        unlisted = replace(self.row, source="archive", collected_at=10)
        rows = [other, self.row, replace(self.row, collected_at=9), unlisted, self.row]
        self.assertEqual(rows, [r["observation"] for r in self.read(rows, None)])
        bounds = MappingProxyType({"gateway": 8, "mirror": 7, "inventory": 6})
        result = self.read(rows, bounds)
        self.assertEqual([self.row, unlisted, self.row], [r["observation"] for r in result])
        for item in result:
            self.assertEqual("match", item["status"])
            self.assertEqual(self.run, item["execution"])
            self.assertEqual([self.link], item["evidence"])

    def test_intersection_and_empty_window(self):
        rows = [self.row, replace(self.row, collected_at=9)]
        self.assertEqual([], self.read(rows, {"gateway": 8}, request_source_since={"gateway": 8}))
        self.assertEqual([], self.read(rows, {"gateway": 8}, request_collected_since=8))
        self.assertEqual([rows[1]], [r["observation"] for r in self.read(
            rows, {"gateway": 9}, request_source_since={"gateway": 8})])

    def test_unavailable_and_restricted(self):
        rows = [replace(self.row, collected_at=11), replace(self.row, collected_at=None),
                replace(self.row, source=""), self.row]
        result = self.read(rows, {"gateway": 12}, execution_grants=[])
        self.assertEqual(["unknown", "unknown", "unknown", "restricted"],
                         [r["status"] for r in result])
        for item in result:
            self.assertIsNone(item["observation"])
            self.assertEqual([], item["evidence"])

    def test_invalid_bounds(self):
        for bounds in ({}, [("a", 2)], {" ": 3}, {2: 3}, {"a": True}, {"a": 3, "b": 2.5}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                self.read([], bounds)
