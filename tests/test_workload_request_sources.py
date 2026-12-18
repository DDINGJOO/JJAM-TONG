import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestSourcesTest(unittest.TestCase):
    def setUp(self):
        self.a = Execution("east", "qa", "relay", "old", "blue", ("eks", "c", "p"))
        self.b = Execution("east", "qa", "relay", "new", "green", ("vm", "pool", "v", "2"))
        self.links = [Link(self.a, "observed", "inventory", 1, 9, 4),
                      Link(self.b, "observed", "stream", 1, 9, 5)]
        self.x = Request("r", 5, self.a.resource, "stream", 6)
        self.y = Request("r", 5, self.b.resource, "meter", 7)

    def read(self, rows, **options):
        return query_workload_requests(iter(rows), self.links, organization="east",
                                       environment="qa", service="relay", known_at=7, **options)

    def test_request_source_is_independent_of_link_source(self):
        rows = [self.y, self.x, self.y]
        self.assertEqual(self.read(rows), self.read(rows, request_sources={"meter", "stream"}))
        selected = self.read(rows, request_sources=frozenset({"stream"}))
        self.assertEqual([self.a], [r["execution"] for r in selected])
        self.assertEqual([self.links[0]], selected[0]["evidence"])
        self.assertEqual([], self.read(rows, request_sources={"inventory"}))

    def test_intersection_keeps_order(self):
        other = replace(self.x, request_id="q")
        earlier = replace(self.x, occurred_at=4)
        rows = [other, self.x, earlier, self.y, self.x]
        options = dict(request_ids={"r"}, request_pairs={("q", 5), ("r", 5)},
                       request_sources={"stream"})
        self.assertEqual([self.x, self.x], [r["observation"] for r in self.read(rows, **options)])
        self.assertEqual([], self.read(rows, occurred_until=5, **options))

    def test_hidden_sources_do_not_affect_results(self):
        rows = [self.y, replace(self.x, collected_at=8), replace(self.x, source=""),
                replace(self.x, collected_at=3), replace(self.x, collected_at=None)]
        expected = self.read(rows, execution_grants=[self.a])
        self.assertEqual(["restricted"] + ["unknown"] * 4, [r["status"] for r in expected])
        self.assertTrue(all(r["observation"] is None for r in expected))
        for source in ("stream", "meter", "absent"):
            self.assertEqual(expected, self.read(rows, execution_grants=[self.a],
                                                 request_sources={source}))

    def test_invalid_sources(self):
        for bad in (None, set(), "meter", ["meter"], {" "}, {"meter", 1}):
            with self.assertRaises(ValueError):
                self.read([], request_sources=bad)
