import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestWindowTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("org", "east", "search", "b1", "blue", ("eks", "c", "uid"))
        self.new = Execution("org", "east", "search", "b2", "green", ("vm", "p", "i", "g"))
        self.links = [Link(self.old, "observed", "cluster", 0, 8, 3),
                      Link(self.new, "observed", "inventory", 4, 12, 9)]
        self.requests = [Request("prior", 3), Request("a", 4, self.old.resource, "trace", 7),
                         Request("b", 4, self.new.resource, "trace", 6),
                         Request("gap", 5), Request("end", 6)]

    def read(self, at=9, **bounds):
        return query_workload_requests(iter(self.requests), iter(self.links), organization="org",
                                       environment="east", service="search", known_at=at, **bounds)

    def test_event_bounds_and_unbounded_defaults(self):
        rows = self.read()
        self.assertEqual([r.request_id for r in self.requests], [r["request_id"] for r in rows])
        self.assertEqual(rows[1:], self.read(occurred_from=4))
        self.assertEqual(rows[:4], self.read(occurred_until=6))
        self.assertEqual([], self.read(occurred_until=0))
        self.assertEqual([], self.read(occurred_from=7))

    def test_overlapping_deployments_at_two_knowledge_cutoffs(self):
        window = dict(occurred_from=4, occurred_until=6)
        early = self.read(7, **window)
        late = self.read(9, **window)
        self.assertEqual(["a", "b", "gap"], [r["request_id"] for r in early])
        self.assertEqual(["match", "unknown", "unknown"], [r["status"] for r in early])
        self.assertEqual("no_link", early[1]["reason"])
        self.assertEqual([self.old, self.new, None], [r["execution"] for r in late])
        self.assertEqual("no_observation", late[2]["reason"])

    def test_window_preserves_execution_restrictions(self):
        first, second = self.read(occurred_from=4, occurred_until=5, execution_grants=[self.old])
        self.assertEqual(self.old, first["execution"])
        self.assertEqual("restricted", second["status"])
        self.assertEqual((None, None, []), (second["execution"], second["observation"], second["evidence"]))

    def test_invalid_bounds(self):
        for start, end in [(False, 2), (0, True), ("3", None), (None, 4.5), (5, 5), (6, 5)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                self.read(occurred_from=start, occurred_until=end)
