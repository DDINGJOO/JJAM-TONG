import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class EventResourceTest(unittest.TestCase):
    def setUp(self):
        self.a = Execution("lab", "dev", "atlas", "b", "one", ("kubernetes", "c", "old"))
        self.b = replace(self.a, resource=("kubernetes", "c", "new"))
        self.links = [Link(item, "observed", "inventory", 1, 10, 4) for item in (self.a, self.b)]
        self.rows = [Request("r", tick, item.resource, "west", 7)
                     for tick in (5, 6) for item in (self.a, self.b)]
        self.selected = frozenset({("r", 5, self.a.resource), ("r", 6, self.b.resource)})

    def read(self, rows, **options):
        return query_workload_requests(rows, self.links, organization="lab", environment="dev",
                                       service="atlas", known_at=8, **options)

    def test_reused_id_in_one_source(self):
        options = dict(request_triples={("r", 5, "west"), ("r", 6, "west")},
                       request_source_resources={("west", self.a.resource), ("west", self.b.resource)})
        self.assertEqual(4, len(self.read(self.rows, **options)))
        result = self.read(self.rows, request_event_resources=self.selected, **options)
        self.assertEqual([self.a, self.b], [item["execution"] for item in result])
        self.assertEqual([self.rows[0], self.rows[3]], [item["observation"] for item in result])

    def test_intersection_and_full_identity(self):
        vm = replace(self.rows[0], resource=("vm", "p", "m", "3"))
        rows = [replace(vm, request_id="other"), replace(vm, resource=("vm", "p", "m", "2")),
                vm, replace(vm, source="east"), vm]
        options = dict(request_event_resources={("r", 5, vm.resource)}, request_sources={"west"})
        self.assertEqual(self.read([vm, vm]), self.read(rows, **options))
        self.assertEqual([], self.read(rows, occurred_from=6, **options))

    def test_no_resource_disclosure(self):
        rows = [self.rows[1], Request("r", 5), replace(self.rows[0], collected_at=9)]
        expected = self.read(rows, execution_grants=[self.a])
        self.assertEqual(["restricted", "unknown", "unknown"], [r["status"] for r in expected])
        for choices in (self.selected, {("r", 5, self.b.resource)}):
            self.assertEqual(expected, self.read(rows, execution_grants=[self.a],
                                                 request_event_resources=choices))

    def test_invalid_selection(self):
        for choices in (None, set(), list(self.selected), {"abc"}, {("r", 5)},
                        {(" ", 5, self.a.resource)}, {("r", True, self.a.resource)},
                        {("r", 5, ("kubernetes", "c"))}):
            with self.assertRaises(ValueError):
                self.read([], request_event_resources=choices)
