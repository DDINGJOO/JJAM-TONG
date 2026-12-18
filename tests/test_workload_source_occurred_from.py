import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class SourceEventStartTest(unittest.TestCase):
    def setUp(self):
        self.run = Execution("group", "dev", "billing", "v2", "green", ("vm", "zone", "n", "3"))
        self.link = Link(self.run, "observed", "inventory", 1, 6, 3)
        self.row = Request("id", 5, self.run.resource, "west", 9)

    def read(self, rows, starts, **options):
        return query_workload_requests(rows, [self.link], organization="group", environment="dev",
                                       service="billing", known_at=10,
                                       request_source_occurred_from=starts, **options)

    def test_event_boundary_and_link_before_collection(self):
        east = replace(self.row, source="east")
        mirror = replace(self.row, source="mirror")
        rows = [east, self.row, mirror, self.row]
        result = self.read(rows, {"west": 5, "east": 6, "inventory": 10},
                           occurred_from=4, occurred_until=6, request_source_until={"west": 9})
        self.assertEqual([self.row, mirror, self.row], [r["observation"] for r in result])
        for item in result:
            self.assertEqual("match", item["status"])
            self.assertEqual(self.run, item["execution"])
            self.assertEqual([self.link], item["evidence"])

    def test_intersection(self):
        for options in (dict(occurred_from=6), dict(occurred_until=5),
                        dict(request_source_until={"west": 8})):
            self.assertEqual([], self.read([self.row], {"west": 2}, **options))
        self.assertEqual([], self.read([self.row], {"west": 6}))

    def test_unavailable_sources_are_not_filtered(self):
        rows = [replace(self.row, source=""), replace(self.row, collected_at=None),
                replace(self.row, collected_at=11), self.row]
        result = self.read(rows, {"west": 6}, execution_grants=[])
        self.assertEqual(["unknown", "unknown", "unknown", "restricted"],
                         [r["status"] for r in result])
        for item in result:
            self.assertIsNone(item["observation"])
            self.assertEqual([], item["evidence"])

    def test_invalid_start(self):
        for starts in ({}, [("west", 1)], {" ": 5}, {1: 3}, {"west": True}, {"east": 2.5}):
            with self.subTest(starts=starts), self.assertRaises(ValueError):
                self.read([], starts)
