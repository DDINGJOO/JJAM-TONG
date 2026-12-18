import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestTriplesTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("west", "qa", "index", "a", "blue", ("eks", "zone", "pod"))
        self.new = Execution("west", "qa", "index", "b", "green", ("vm", "pool", "node", "2"))
        self.links = [Link(item, "observed", "catalog", 1, 12, 4)
                      for item in (self.old, self.new)]
        self.x = Request("x", 5, self.old.resource, "edge", 7)
        self.y = Request("y", 6, self.new.resource, "worker", 7)
        self.keys = frozenset({("x", 5, "edge"), ("y", 6, "worker")})

    def read(self, rows, **filters):
        return query_workload_requests(iter(rows), self.links, organization="west",
                                       environment="qa", service="index", known_at=8, **filters)

    def test_swapped_sources_and_reused_id(self):
        swapped = [replace(self.x, source="worker"), replace(self.y, source="edge")]
        broad = dict(request_pairs={("x", 5), ("y", 6)}, request_sources={"edge", "worker"})
        self.assertEqual(2, len(self.read(swapped, **broad)))
        self.assertEqual([], self.read(swapped, request_triples=self.keys, **broad))
        rows = [self.y, *swapped, self.x, replace(self.x, occurred_at=6), self.y]
        selected = self.read(rows, request_triples=self.keys)
        self.assertEqual([self.new, self.old, self.new], [r["execution"] for r in selected])

    def test_intersection_and_multiple_sources_per_event(self):
        second = replace(self.x, source="mirror")
        rows = [self.x, second, self.y]
        options = dict(request_triples=self.keys | {("x", 5, "mirror")}, request_pairs={("x", 5)})
        self.assertEqual(self.read(rows[:2]), self.read(rows, **options))
        self.assertEqual(self.read([second]), self.read(rows, request_sources={"mirror"}, **options))
        self.assertEqual([], self.read(rows, request_ids={"y"}, **options))
        self.assertEqual([], self.read(rows, occurred_from=6, **options))

    def test_nonvisible_observations_keep_status_without_testing_source(self):
        rows = [self.y, Request("x", 5), replace(self.x, collected_at=9),
                replace(self.x, collected_at=4)]
        expected = self.read(rows, execution_grants=[self.old])
        self.assertEqual(["restricted", "unknown", "unknown", "unknown"],
                         [r["status"] for r in expected])
        self.assertTrue(all(r["observation"] is None for r in expected))
        for keys in (self.keys, {("x", 5, "other"), ("y", 6, "other")}):
            self.assertEqual(expected, self.read(rows + [Request("x", 6)],
                                                 execution_grants=[self.old], request_triples=keys))

    def test_invalid_selection(self):
        for invalid in (None, set(), list(self.keys), {"abc"}, {("x", 5)}, {(" ", 5, "a")},
                        {("x", True, "a")}, {("x", 5.0, "a")}, {("x", 5, "")}, {("x", 5, 1)}):
            with self.assertRaises(ValueError):
                self.read([], request_triples=invalid)
