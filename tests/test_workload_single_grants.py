import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload, query_workload_page


class SingleExecutionTest(unittest.TestCase):
    def setUp(self):
        self.run = Execution("studio", "west", "render", "b", "d", ("vm", "pool", "host", "2"))
        self.row = Link(self.run, "observed", "inventory", 1, 8, 4)
        self.old = replace(self.run, resource=("vm", "pool", "host", "1"))
        self.times = dict(valid_at=3, known_at=4)

    def test_revoked_after_listing(self):
        page = query_workload_page([self.row], organization="studio", environment="west",
                                   service="render", grant_revision="a", limit=1,
                                   execution_grants=[self.run], **self.times)
        selected = page["evidence"][0].execution

        def unreadable():
            self.fail("read after revocation")
            yield

        for grants in ([], [self.old], [replace(self.run, build="next")]):
            self.assertEqual(query_workload(unreadable(), selected, execution_grants=grants,
                                            **self.times),
                             dict(status="restricted", reason="execution_scope", evidence=[]))

    def test_generation_and_missing_source(self):
        old = replace(self.row, execution=self.old)
        broken = replace(old, source="")
        for row in (old, broken):
            self.assertEqual(query_workload([row], self.run, execution_grants={self.run},
                                            **self.times)["reason"], "no_link")
        rows = [broken, self.row]
        self.assertEqual(query_workload(rows, self.run, execution_grants=(self.run,), **self.times),
                         dict(status="match", reason=None, evidence=[self.row]))
        self.assertEqual(query_workload(rows, self.run, **self.times)["status"], "partial")
        self.assertEqual(query_workload([old], self.run, **self.times)["reason"], "identity_mismatch")
        self.assertEqual(query_workload(rows, self.run, execution_grants=[self.run, self.old],
                                        **self.times)["status"], "partial")

    def test_incomplete_grant(self):
        for grants in (None, [replace(self.run, resource=("eks", "cluster", ""))]):
            with self.assertRaises(ValueError):
                query_workload([], self.run, execution_grants=grants, **self.times)
