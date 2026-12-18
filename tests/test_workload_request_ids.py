import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestIdsTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("west", "qa", "ledger", "a", "one", ("vm", "pool", "i", "1"))
        self.new = Execution("west", "qa", "ledger", "b", "two", ("vm", "pool", "i", "2"))
        self.links = [Link(self.old, "observed", "inventory", 1, 10, 3),
                      Link(self.new, "observed", "inventory", 2, 12, 8)]
        self.rows = [Request("x", 4), Request("x", 5, self.old.resource, "obs", 5),
                     Request("X", 5), Request("gap", 5),
                     Request("x", 5, self.new.resource, "obs", 6), Request("gap", 6)]

    def read(self, at=8, **options):
        return query_workload_requests(iter(self.rows), iter(self.links), organization="west",
                                       environment="qa", service="ledger", known_at=at, **options)

    def test_overlap_and_reused_id(self):
        options = dict(request_ids={"x", "gap"}, occurred_from=5, occurred_until=6)
        early = self.read(6, **options)
        self.assertEqual(["x", "gap", "x"], [r["request_id"] for r in early])
        self.assertEqual([None, "no_observation", "no_link"], [r["reason"] for r in early])
        self.assertEqual([self.old, None, self.new], [r["execution"] for r in self.read(**options)])

    def test_grant_does_not_follow_reused_id(self):
        first, second = self.read(request_ids=frozenset({"x"}), occurred_from=5,
                                  execution_grants=[self.old])
        self.assertEqual(self.old, first["execution"])
        self.assertEqual(("restricted", None, None, []),
                         (second["status"], second["observation"], second["execution"], second["evidence"]))

    def test_default_empty_and_invalid(self):
        self.assertEqual([r.request_id for r in self.rows], [r["request_id"] for r in self.read()])
        self.assertEqual([], self.read(request_ids={"absent"}))
        for invalid in (None, set(), frozenset(), "x", ["x"], {"x", " "}, {1}, {"x": True}):
            with self.assertRaises(ValueError):
                self.read(request_ids=invalid)
