import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class SourceEventEndTest(unittest.TestCase):
    old = Execution("org", "qa", "ledger", "b1", "blue", ("vm", "zone", "node", "1"))
    new = replace(old, build="b2", deployment="green", resource=("vm", "zone", "node", "2"))
    before = Request("shared", 4, old.resource, "edge", 9)
    after = Request("shared", 5, new.resource, "edge", 9)

    def read(self, rows, ends, **options):
        links = [Link(self.new, "observed", "inventory", 5, 12, 7),
                 Link(self.old, "observed", "inventory", 1, 5, 6)]
        return query_workload_requests(rows, links, organization="org", environment="qa",
                                       service="ledger", known_at=10,
                                       request_source_occurred_until=ends, **options)

    def test_cutover_is_per_source_and_uses_event_time(self):
        mirror = replace(self.after, source="mirror")
        other = replace(self.after, source="batch")
        rows = [self.before, self.after, mirror, other]
        result = self.read(rows, {"edge": 5, "mirror": 6, "inventory": 2},
                           request_source_occurred_from={"edge": 4}, occurred_until=7)
        self.assertEqual([self.before, mirror, other], [r["observation"] for r in result])
        self.assertEqual([self.old, self.new, self.new], [r["execution"] for r in result])
        wrong = replace(mirror, resource=self.old.resource)
        self.assertIsNone(self.read([wrong], {"mirror": 6})[0]["execution"])

    def test_empty_intersections(self):
        for options in (dict(occurred_from=5), dict(occurred_until=4),
                        dict(request_source_occurred_from={"edge": 5}),
                        dict(request_source_until={"edge": 8})):
            with self.subTest(options=options):
                self.assertEqual([], self.read([self.before, self.after], {"edge": 5}, **options))

    def test_unavailable_and_denied_observations_keep_their_status(self):
        rows = [replace(self.after, source=""), replace(self.after, collected_at=None),
                replace(self.after, collected_at=11), self.after]
        result = self.read(rows, {"edge": 5}, execution_grants=[self.old])
        self.assertEqual(["unknown", "unknown", "unknown", "restricted"],
                         [r["status"] for r in result])
        for item in result:
            self.assertIsNone(item["observation"])
            self.assertEqual([], item["evidence"])

    def test_invalid_ends(self):
        for ends in ({}, [("edge", 5)], {" ": 5}, {1: 3}, {"edge": False}, {"edge": 4.5}):
            with self.subTest(ends=ends), self.assertRaises(ValueError):
                self.read([], ends)
