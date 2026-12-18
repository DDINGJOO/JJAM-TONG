import unittest
from dataclasses import replace
from types import MappingProxyType

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class SourceSinceTest(unittest.TestCase):
    def setUp(self):
        self.run = Execution("org", "qa", "ledger", "rev", "blue", ("vm", "pool", "a", "2"))
        self.link = Link(self.run, "observed", "inventory", 1, 15, 2)
        self.row = Request("r", 4, self.run.resource, "edge", 8)

    def read(self, rows, since, **options):
        return query_workload_requests(rows, [self.link], organization="org", environment="qa",
                                       service="ledger", known_at=10, request_source_since=since,
                                       **options)

    def test_same_event_and_older_link(self):
        mirror = replace(self.row, source="mirror")
        latest = replace(self.row, collected_at=10)
        rows = [self.row, mirror, latest, mirror]
        self.assertEqual(rows, [r["observation"] for r in self.read(rows, None)])
        result = self.read(rows, MappingProxyType({"edge": 8, "mirror": 7, "inventory": 9}))
        self.assertEqual([mirror, latest, mirror], [r["observation"] for r in result])
        for record in result:
            self.assertEqual("match", record["status"])
            self.assertEqual(self.run, record["execution"])
            self.assertEqual([self.link], record["evidence"])

    def test_global_window_and_unlisted_sources(self):
        other = replace(self.row, source="cache", collected_at=9)
        rows = [self.row, other]
        result = self.read(rows, {"edge": 6}, request_collected_since=8)
        self.assertEqual([other], [r["observation"] for r in result])
        self.assertEqual([], self.read(rows, {"edge": 8}, request_source_max_delay={"cache": 4}))

    def test_unknown_and_restricted_stay_unresolved(self):
        rows = [replace(self.row, collected_at=None), replace(self.row, source=""),
                replace(self.row, collected_at=11), self.row]
        result = self.read(rows, {"edge": 9}, execution_grants=[])
        self.assertEqual(["unknown", "unknown", "unknown", "restricted"],
                         [r["status"] for r in result])
        for record in result:
            self.assertIsNone(record["observation"])
            self.assertEqual([], record["evidence"])

    def test_bad_cutoffs(self):
        for since in ({}, [("x", 5)], {" ": 5}, {3: 5}, {"x": True}, {"x": 1.5},
                      {"x": 10}, {"x": 2, "y": 11}):
            with self.subTest(since=since), self.assertRaises(ValueError):
                self.read([], since)
