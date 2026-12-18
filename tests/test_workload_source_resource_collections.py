import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class ResourceCollectionsTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("lab", "qa", "relay", "b1", "blue", ("kubernetes", "west", "p1"))
        self.new = Execution("lab", "qa", "relay", "b2", "green", ("vm", "west", "node", "2"))
        self.links = [Link(item, "observed", "inventory", 1, 12, 4)
                      for item in (self.old, self.new)]
        self.rows = [Request("r", 5, item.resource, "edge", tick)
                     for item in (self.old, self.new) for tick in (6, 8)]
        self.selection = frozenset({("edge", self.old.resource, 8), ("edge", self.new.resource, 6)})

    def read(self, rows, **options):
        return query_workload_requests(rows, self.links, organization="lab", environment="qa",
                                       service="relay", known_at=8, **options)

    def test_overlapping_deployments(self):
        self.assertEqual(4, len(self.read(self.rows)))
        rows = [replace(self.rows[1], source="mirror"), *self.rows]
        result = self.read(rows, request_source_resource_collections=self.selection)
        self.assertEqual(2, len(result))
        self.assertEqual([self.rows[1], self.rows[2]], [r["observation"] for r in result])
        self.assertEqual([self.old, self.new], [r["execution"] for r in result])
        self.assertEqual(self.read([self.rows[2]]), self.read(
            rows, request_source_resource_collections=set(self.selection),
            request_source_collections={("edge", 6)}))
        self.assertEqual([], self.read(rows, request_source_resource_collections=self.selection,
                                       request_sources={"mirror"}))

    def test_hidden_observations_keep_their_status(self):
        rows = [self.rows[1], Request("r", 5), replace(self.rows[2], collected_at=9)]
        expected = self.read(rows, execution_grants=[])
        self.assertEqual(["restricted", "unknown", "unknown"], [r["status"] for r in expected])
        self.assertTrue(all(r["observation"] is None for r in expected))
        for selection in (self.selection, {("edge", self.new.resource, 9)}):
            self.assertEqual(expected, self.read(rows, execution_grants=[],
                                                 request_source_resource_collections=selection))

    def test_invalid_selection_even_without_requests(self):
        resource = self.old.resource
        for value in (None, set(), list(self.selection), {"abc"}, {("edge", resource)},
                      {(" ", resource, 8)}, {("edge", ("vm", "west", "node"), 8)},
                      {("edge", resource, True)}, {("edge", resource, 8.0)}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read([], request_source_resource_collections=value)
