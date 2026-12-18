import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestCollectionTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("a", "dev", "queue", "v1", "blue", ("vm", "pool", "node", "1"))
        self.new = replace(self.old, build="v2", deployment="green", resource=("vm", "pool", "node", "2"))
        self.links = [Link(self.old, "observed", "inventory", 1, 6, 3),
                      Link(self.new, "observed", "inventory", 6, 12, 7)]
        self.late = Request("r", 4, self.old.resource, "stream", 10)

    def read(self, rows, **options):
        return query_workload_requests(iter(rows), self.links, organization="a",
                                       environment="dev", service="queue", known_at=10, **options)

    def test_collection_window_preserves_earlier_links(self):
        early = replace(self.late, collected_at=8)
        recent = Request("r", 7, self.new.resource, "stream", 9)
        rows = [early, recent, self.late]
        self.assertEqual([self.old, self.new, self.old], [r["execution"] for r in self.read(rows)])
        selected = self.read(rows, request_collected_since=8)
        self.assertEqual([self.new, self.old], [r["execution"] for r in selected])
        self.assertEqual([self.links[0]], selected[1]["evidence"])

    def test_intersection(self):
        rows = [self.late, replace(self.late, source="other"), replace(self.late, occurred_at=5)]
        result = self.read(rows, request_collected_since=8, occurred_until=5,
                           request_triples={("r", 4, "stream"), ("r", 5, "stream")})
        self.assertEqual([self.late], [r["observation"] for r in result])
        self.assertEqual([], self.read(rows, request_collected_since=8, request_sources={"none"}))
        self.assertEqual([], self.read([replace(self.late, collected_at=8)], request_collected_since=8))

    def test_hidden_and_unconfirmed_observations_stay_unresolved(self):
        rows = [replace(self.late, collected_at=t) for t in (None, 11, True, 3)]
        rows.append(Request("q", 7, self.new.resource, "other", 8))
        baseline = self.read(rows, execution_grants=[self.old])
        self.assertEqual(["unknown"] * 4 + ["restricted"], [r["status"] for r in baseline])
        self.assertTrue(all(r["observation"] is None for r in baseline))
        self.assertEqual(baseline, self.read(rows, execution_grants=[self.old], request_collected_since=8))

    def test_invalid_cutoff(self):
        for bad in (True, "8", 8.0, 10, 11):
            with self.assertRaises(ValueError):
                self.read([], request_collected_since=bad)
