import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class SourceResourceTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("org", "qa", "map", "b", "one", ("kubernetes", "c", "uid1"))
        self.new = replace(self.old, resource=("kubernetes", "c", "uid2"))
        self.vm = replace(self.old, resource=("vm", "pool", "machine", "3"))
        self.links = [Link(item, "observed", "inventory", 1, 10, 4)
                      for item in (self.old, self.new, self.vm)]
        self.a = Request("id", 5, self.old.resource, "left", 6)
        self.b = Request("id", 5, self.new.resource, "right", 6)
        self.pairs = frozenset({("left", self.old.resource), ("right", self.new.resource)})

    def read(self, rows, **options):
        return query_workload_requests(rows, self.links, organization="org", environment="qa",
                                       service="map", known_at=7, **options)

    def test_reused_name_and_swapped_observations(self):
        swapped = [replace(self.a, source="right"), replace(self.b, source="left")]
        self.assertEqual(2, len(self.read(swapped)))
        self.assertEqual([], self.read(swapped, request_source_resources=self.pairs))
        selected = self.read([self.b, *swapped, self.a], request_source_resources=self.pairs)
        self.assertEqual([self.new, self.old], [row["execution"] for row in selected])

    def test_multiple_resources_and_intersection(self):
        vm = replace(self.a, resource=self.vm.resource)
        rows = [self.a, vm, replace(vm, resource=("vm", "pool", "machine", "2")), self.b]
        selected = self.read(rows, request_source_resources=set(self.pairs) | {("left", vm.resource)},
                             request_triples={("id", 5, "left")})
        self.assertEqual(self.read([self.a, vm]), selected)

    def test_hidden_and_missing_observations_do_not_reveal_pair_membership(self):
        rows = [self.b, Request("id", 5), replace(self.a, collected_at=8)]
        expected = self.read(rows, execution_grants=[self.old])
        self.assertEqual(["restricted", "unknown", "unknown"], [r["status"] for r in expected])
        self.assertTrue(all(r["observation"] is None for r in expected))
        for pairs in (self.pairs, {("other", self.vm.resource)}):
            self.assertEqual(expected, self.read(rows, execution_grants=[self.old],
                                                 request_source_resources=pairs))

    def test_invalid_pairs(self):
        for value in (None, set(), list(self.pairs), {"ab"}, {("left",)}, {(" ", self.old.resource)},
                      {("left", ("kubernetes", "c"))}, {("left", ("vm", "p", "m", ""))}):
            with self.assertRaises(ValueError):
                self.read([], request_source_resources=value)
