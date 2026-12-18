import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestMaxDelayTest(unittest.TestCase):
    def setUp(self):
        self.old = Execution("team", "dev", "queue", "v1", "west", ("vm", "cluster", "node", "1"))
        self.new = replace(self.old, build="v2", resource=("vm", "cluster", "node", "2"))
        self.links = [Link(self.old, "observed", "audit", 1, 8, 2),
                      Link(self.new, "observed", "audit", 8, 20, 9)]
        self.first = Request("id", 6, self.old.resource, "capture", 9)
        self.second = Request("id", 10, self.new.resource, "capture", 12)

    def read(self, rows, **options):
        return query_workload_requests(rows, self.links, organization="team",
                                       environment="dev", service="queue", known_at=12, **options)

    def test_recollection_after_generation_change(self):
        late = replace(self.first, collected_at=12)
        rows = [late, self.first, self.second]
        self.assertEqual(rows, [r["observation"] for r in self.read(rows)])
        selected = self.read(rows, max_request_delay=3)
        self.assertEqual([self.first, self.second], [r["observation"] for r in selected])
        self.assertEqual([self.old, self.new], [r["execution"] for r in selected])
        exact = self.read(rows, min_request_delay=3, max_request_delay=3)
        self.assertEqual([self.first], [r["observation"] for r in exact])
        self.assertEqual([], self.read(rows, max_request_delay=1))

    def test_zero_and_collection_cutoff(self):
        instant = replace(self.second, collected_at=10)
        rows = [self.first, instant, self.second]
        self.assertEqual([instant], [r["observation"] for r in self.read(rows, max_request_delay=0)])
        self.assertEqual([], self.read(rows, max_request_delay=0, request_collected_since=10))

    def test_unknown_and_restricted_survive_delay_filter(self):
        rows = [replace(self.first, collected_at=t) for t in (None, True, 5, 13)]
        result = self.read(rows + [self.second], execution_grants=[self.old], max_request_delay=0)
        self.assertEqual(["unknown"] * 4 + ["restricted"], [r["status"] for r in result])
        self.assertTrue(all(r["observation"] is None for r in result))
        self.links.append(replace(self.links[0], execution=replace(self.old, build="other")))
        partial, = self.read([self.first], execution_grants=[self.old], max_request_delay=0)
        self.assertEqual(("partial", "execution_scope"), (partial["status"], partial["reason"]))
        self.assertEqual([self.links[0]], partial["evidence"])

    def test_invalid_bounds(self):
        for value in (-1, False, True, 1.0, "1"):
            with self.assertRaises(ValueError):
                self.read([], max_request_delay=value)
        with self.assertRaises(ValueError):
            self.read([], min_request_delay=1, max_request_delay=0)
