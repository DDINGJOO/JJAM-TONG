import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class ExecutionPageTest(unittest.TestCase):
    def setUp(self):
        self.options = dict(organization="lab", environment="test", service="queue",
                            valid_at=3, known_at=5, grant_revision="v1", limit=2)
        self.rows = [Link(Execution("lab", "test", "queue", "build", "deploy",
                                   ("vm", "zone", "node", generation)),
                          "observed", "inventory", 1, 9, 4) for generation in "abc"]
        self.allowed = [row.execution for row in self.rows]
        self.hidden = replace(self.rows[0], source="hidden",
                              execution=replace(self.allowed[0], build="other"))

    def page(self, rows, grants, cursor=None):
        return query_workload_page(rows, execution_grants=grants, cursor=cursor, **self.options)

    def test_exact_limit(self):
        result = self.page([self.hidden, *self.rows, replace(self.hidden, valid_until=0)],
                           self.allowed[:2])
        self.assertEqual(result, dict(status="match", reason=None, evidence=self.rows[:2],
                                      cursor=None))

    def test_visible_snapshot_only(self):
        first = self.page(self.rows, self.allowed)
        self.assertEqual("query_limit", first["reason"])
        self.assertEqual(first, self.page([self.hidden, *self.rows], self.allowed[::-1]))
        last = self.page([*self.rows, self.hidden], self.allowed, first["cursor"])
        self.assertEqual(self.rows[2:], last["evidence"])
        self.assertIsNone(last["cursor"])
        for grants in ([], self.allowed[:2], self.allowed + [self.hidden.execution]):
            with self.assertRaises(ValueError):
                self.page(self.rows, grants, first["cursor"])

    def test_scope_and_missing_data(self):
        for grants in ([], [replace(self.allowed[0], environment="elsewhere")]):
            self.assertEqual("restricted", self.page(self.rows, grants)["status"])
        self.assertEqual("unknown", self.page([self.hidden], self.allowed)["status"])
        self.assertEqual("partial", self.page([replace(self.rows[1], source="")],
                                              self.allowed)["status"])
        with self.assertRaises(ValueError):
            self.page(self.rows, None)
