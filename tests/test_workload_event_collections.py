import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class EventCollectionsTest(unittest.TestCase):
    def setUp(self):
        self.execution = Execution("lab", "qa", "index", "b", "blue", ("kubernetes", "c", "uid"))
        self.links = [Link(self.execution, "observed", "inventory", 1, 12, 4)]
        self.rows = [Request("job", event, self.execution.resource, "edge", tick)
                     for event in (5, 6) for tick in (7, 8)]
        self.selection = frozenset({("job", 5, 8), ("job", 6, 7)})

    def read(self, rows, **options):
        return query_workload_requests(rows, self.links, organization="lab", environment="qa",
                                       service="index", known_at=8, **options)

    def test_repeated_collections(self):
        rows = self.rows + [replace(self.rows[1], request_id="other")]
        self.assertEqual(5, len(self.read(rows)))
        result = self.read(rows, request_event_collections=self.selection)
        self.assertEqual(self.rows[1:3], [r["observation"] for r in result])
        self.assertEqual([self.execution] * 2, [r["execution"] for r in result])
        self.assertEqual(self.read([rows[1]]), self.read(rows, request_collected_since=7,
                                                        request_event_collections=self.selection))
        self.assertEqual([], self.read(rows, request_sources={"core"},
                                       request_event_collections=self.selection))

    def test_hidden_collections_remain_unresolved(self):
        rows = [self.rows[0], replace(self.rows[0], collected_at=9), Request("job", 5)]
        expected = self.read(rows, execution_grants=[])
        self.assertEqual(["restricted", "unknown", "unknown"], [r["status"] for r in expected])
        self.assertTrue(all(r["observation"] is None for r in expected))
        for selection in (self.selection, {("job", 5, 7), ("job", 5, 9)}):
            self.assertEqual(expected, self.read(rows, execution_grants=[],
                                                 request_event_collections=selection))

    def test_invalid_selection(self):
        for value in (None, set(), list(self.selection), {"job"}, {("job", 5)}, {(" ", 5, 7)},
                      {("job", True, 7)}, {("job", 5, False)}, {("job", 5, "7")}):
            with self.assertRaises(ValueError):
                self.read([], request_event_collections=value)
