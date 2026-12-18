import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestHistoryTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("team", "west", "mail", "a", "r1", ("eks", "cluster", "uid1"))
        self.new = replace(self.old, build="b", deployment="r2", resource=("eks", "cluster", "uid2"))
        self.first = Link(self.old, "observed", "inventory", 0, 6, 2)
        self.second = Link(self.new, "observed", "update", 3, 40, 5)
        self.requests = [Request("one", 3, self.old.resource, "trace", 4),
                         Request("two", 3, self.new.resource, "trace", 4), Request("three", 3)]

    def read(self, at, *links):
        return query_workload_requests(self.requests, iter(links), organization="team",
                                       environment="west", service="mail", known_at=at)

    def test_late_relation_does_not_rewrite_previous_results(self):
        early = self.read(4, self.first, self.second)
        late = self.read(30, self.second, self.first)
        self.assertEqual([self.old, None, None], [r["execution"] for r in early])
        self.assertEqual([self.old, self.new, None], [r["execution"] for r in late])
        self.assertEqual([], early[1]["evidence"])
        self.assertEqual([self.second], late[1]["evidence"])
        self.assertEqual(self.requests[1], late[1]["observation"])
        self.assertEqual((3, 30), (late[1]["occurred_at"], late[1]["known_at"]))
        self.assertEqual("no_observation", late[2]["reason"])

    def test_scope_generation_and_half_open_interval(self):
        others = [replace(self.first, execution=replace(self.old, **change)) for change in
                  (dict(organization="other"), dict(environment="east"), dict(service="other"),
                   dict(resource=("eks", "elsewhere", "uid1")))]
        row = self.read(5, *others, self.second, replace(self.first, valid_until=3))[0]
        self.assertEqual(("no_link", []), (row["reason"], row["evidence"]))
        self.assertIsNone(self.read(3, self.first)[0]["observation"])

    def test_ambiguous_and_incomplete(self):
        conflict = replace(self.first, execution=replace(self.old, build="other"))
        for link, expected in [(conflict, "conflict"), (replace(self.first, source=""), "partial")]:
            row = self.read(5, self.first, link)[0]
            self.assertEqual(expected, row["status"])
            self.assertIsNone(row["execution"])
        self.assertEqual("declaration_only", self.read(5, replace(self.first, kind="declared"))[0]["reason"])
        with self.assertRaises(ValueError):
            self.read(True)
