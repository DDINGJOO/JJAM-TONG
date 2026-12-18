import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class SourceCollectionsTest(unittest.TestCase):
    def setUp(self):
        self.execution = Execution("lab", "qa", "queue", "b2", "green", ("kubernetes", "c", "uid"))
        self.links = [Link(self.execution, "observed", "inventory", 1, 12, 4)]
        self.rows = [Request("job", 5, self.execution.resource, source, tick)
                     for source in ("edge", "worker") for tick in (6, 7, 8)]
        self.selection = frozenset({("edge", 6), ("edge", 8), ("worker", 7)})

    def read(self, rows, **options):
        return query_workload_requests(rows, self.links, organization="lab", environment="qa",
                                       service="queue", known_at=8, **options)

    def test_disjoint_collections_intersect_event_and_source_filters(self):
        self.assertEqual(6, len(self.read(self.rows)))
        result = self.read(self.rows, request_source_collections=self.selection)
        self.assertEqual([self.rows[i] for i in (0, 2, 4)], [r["observation"] for r in result])
        self.assertEqual([self.execution] * 3, [r["execution"] for r in result])
        self.assertEqual(self.read([self.rows[4]]), self.read(
            self.rows, request_source_collections=set(self.selection),
            request_event_collections={("job", 5, 7)}))
        self.assertEqual([], self.read(self.rows, request_source_collections=self.selection,
                                       request_sources={"worker"}, request_collected_since=7))

    def test_unavailable_observations_cannot_be_probed(self):
        rows = [self.rows[0], replace(self.rows[0], collected_at=9), Request("job", 5)]
        expected = self.read(rows, execution_grants=[])
        self.assertEqual(["restricted", "unknown", "unknown"], [r["status"] for r in expected])
        self.assertTrue(all(r["observation"] is None for r in expected))
        for selection in (self.selection, {("edge", 9)}):
            self.assertEqual(expected, self.read(rows, execution_grants=[],
                                                 request_source_collections=selection))

    def test_invalid_pairs_even_without_rows(self):
        for value in (None, set(), list(self.selection), {"ab"}, {("edge",)}, {(" ", 6)},
                      {("edge", True)}, {("edge", 6.0)}, {("edge", "6")}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read([], request_source_collections=value)
