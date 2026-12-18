import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestPairsTest(unittest.TestCase):
    def setUp(self):
        self.a = Execution("north", "dev", "queue", "a", "one", ("vm", "pool", "i", "1"))
        self.b = Execution("north", "dev", "queue", "b", "two", ("vm", "pool", "i", "2"))
        self.links = [Link(self.a, "observed", "inventory", 1, 10, 3),
                      Link(self.b, "observed", "inventory", 2, 10, 8)]
        self.rows = [Request("x", 6), Request("x", 5, self.a.resource, "log", 5),
                     Request("y", 6), Request("y", 5), Request("x", 5, self.b.resource, "log", 6)]
        self.pairs = {("x", 5), ("y", 6)}

    def read(self, at=8, **options):
        return query_workload_requests(iter(self.rows), self.links, organization="north",
                                       environment="dev", service="queue", known_at=at, **options)

    def test_exact_pairs_preserve_order_and_builds(self):
        result = self.read(request_pairs=self.pairs)
        self.assertEqual([("x", 5, self.a), ("y", 6, None), ("x", 5, self.b)],
                         [(r["request_id"], r["occurred_at"], r["execution"]) for r in result])
        self.assertEqual("no_observation", result[1]["reason"])
        self.assertEqual("no_link", self.read(6, request_pairs=self.pairs)[2]["reason"])

    def test_intersection_and_grants(self):
        options = dict(request_pairs=frozenset(self.pairs), request_ids={"x"})
        self.assertEqual([], self.read(occurred_from=6, **options))
        self.assertEqual([], self.read(occurred_until=5, **options))
        first, last = self.read(execution_grants=[self.a], **options)
        self.assertEqual(self.a, first["execution"])
        self.assertEqual(("restricted", None, None, []),
                         (last["status"], last["observation"], last["execution"], last["evidence"]))

    def test_default_absent_and_invalid(self):
        self.assertEqual(len(self.rows), len(self.read()))
        self.assertEqual([], self.read(request_pairs={("z", 5)}))
        for invalid in (None, set(), [("x", 5)], {"xy"}, {("x",)}, {(" ", 1)},
                        {("x", True)}, {("y", 6), ("x", 5.0)}, {(1, 2)}):
            with self.assertRaises(ValueError):
                self.read(request_pairs=invalid)
