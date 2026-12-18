import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, Request, query_workload_requests


class RequestCutoffTest(unittest.TestCase):
    def setUp(self):
        self.run_info = Execution("o", "test", "maps", "b", "d", ("kubernetes", "c", "uid"))
        self.link = Link(self.run_info, "observed", "inventory", 1, 9, 4)
        self.request = Request("r", 4, self.run_info.resource, "trace", 4)

    def read(self, request, **options):
        row, = query_workload_requests([request], [self.link], organization="o",
                                       environment="test", service="maps", known_at=4, **options)
        return row

    def test_inclusive_cutoff(self):
        row = self.read(self.request, execution_grants=[self.run_info])
        self.assertEqual((row["status"], row["execution"]), ("match", self.run_info))

    def test_bad_time_never_returns_the_observation(self):
        for tick, reason in [(3, "collection_before_event"), ("4", "invalid_collection_time"),
                             (True, "invalid_collection_time"), (None, "no_observation"),
                             (5, "no_observation")]:
            with self.subTest(tick=tick):
                row = self.read(replace(self.request, collected_at=tick))
                self.assertEqual((row["status"], row["reason"]), ("unknown", reason))
                self.assertEqual((row["observation"], row["execution"], row["evidence"]),
                                 (None, None, []))

    def test_scope_and_origin_precede_diagnostics(self):
        bad = replace(self.request, collected_at="bad")
        for request in (replace(bad, source=""), replace(bad, resource=())):
            self.assertEqual(self.read(request)["reason"], "no_observation")
        for tick in ("bad", 3):
            row = self.read(replace(bad, collected_at=tick), execution_grants=[])
            self.assertEqual((row["status"], row["reason"]), ("restricted", "execution_scope"))
            self.assertIsNone(row["observation"])
            self.assertEqual(row["evidence"], [])
