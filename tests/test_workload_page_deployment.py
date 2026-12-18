import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class DeploymentPageTest(unittest.TestCase):
    def setUp(self):
        self.run = Execution("unit", "west", "mail", "b", "green", ("vm", "pool", "i", "2"))
        self.blue = replace(self.run, deployment="blue")
        self.old = replace(self.run, build="old")
        self.first = Link(self.run, "observed", "agent", 1, 5, 3)
        self.last = replace(self.first, source="inventory")
        self.rows = [replace(self.first, execution=self.blue), self.first,
                     replace(self.first, execution=self.old), self.last]

    def page(self, rows, **opts):
        return query_workload_page(iter(rows), organization="unit", environment="west",
                                   service="mail", valid_at=2, known_at=3, grant_revision="g",
                                   limit=1, **opts)

    def test_interleaved_rollouts(self):
        self.assertEqual(self.page(self.rows, build="b")["evidence"], self.rows[:1])
        opts = dict(build="b", deployment="green")
        first = self.page(self.rows, **opts)
        self.assertEqual(first["evidence"], [self.first])
        self.assertEqual(first["reason"], "query_limit")
        self.assertEqual(self.page(self.rows, cursor=first["cursor"], **opts),
                         dict(status="match", reason=None, evidence=[self.last], cursor=None))

    def test_cursor_and_revocation(self):
        rows = [self.first, self.last]
        opts = dict(build="b", deployment="green", execution_grants=[self.run])
        cursor = self.page(rows, **opts)["cursor"]
        for changes in ({"deployment": "blue"}, {"execution_grants": [self.old, self.blue]}):
            changed = dict(opts, **changes)
            self.assertEqual(self.page(rows, **changed)["status"], "restricted")
            with self.assertRaises(ValueError):
                self.page(rows, cursor=cursor, **changed)
        del opts["deployment"]
        with self.assertRaises(ValueError):
            self.page(rows, cursor=cursor, **opts)

    def test_unidentified_deployment(self):
        for invalid in (None, " ", 1):
            with self.assertRaises(ValueError):
                self.page(self.rows, deployment=invalid)
        missing = replace(self.first, execution=replace(self.run, deployment=""))
        result = self.page([missing, self.first], deployment="green")
        self.assertEqual(result["reason"], "incomplete_link")
        self.assertEqual(result["evidence"], [self.first])
        self.assertEqual(self.page(self.rows, deployment="absent")["status"], "unknown")
