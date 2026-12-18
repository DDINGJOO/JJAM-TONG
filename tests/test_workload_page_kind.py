import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class WorkloadKindTest(unittest.TestCase):
    def setUp(self):
        self.target = Execution("lab", "west", "tiles", "b", "d", ("kubernetes", "c", "p"))
        self.plan = Link(self.target, "declared", "manifest", 1, 8, 2)
        self.first = replace(self.plan, kind="observed", source="inventory")
        self.last = replace(self.first, source="runtime")
        self.rows = [self.plan, self.first, replace(self.plan, source="catalog"), self.last]

    def page(self, rows, **options):
        return query_workload_page(rows, organization="lab", environment="west", service="tiles",
                                   valid_at=4, known_at=5, grant_revision="v", limit=1, **options)

    def test_kind_before_limit_and_bound_cursor(self):
        first = self.page(self.rows, kind="observed")
        self.assertEqual(first["evidence"], [self.first])
        self.assertEqual(first["reason"], "query_limit")
        last = self.page(self.rows, kind="observed", cursor=first["cursor"])
        self.assertEqual(last, dict(status="match", reason=None, evidence=[self.last], cursor=None))
        for options in ({}, {"kind": "declared"}):
            self.assertEqual(self.page(self.rows, **options)["evidence"], [self.plan])
            with self.assertRaises(ValueError):
                self.page(self.rows, cursor=first["cursor"], **options)

    def test_unknown_kind_and_time(self):
        unknown = replace(self.plan, kind="unconfirmed")
        rows = [self.plan, replace(self.first, valid_until=4), replace(unknown, collected_at=6)]
        self.assertEqual(self.page(rows, kind="observed"),
                         dict(status="unknown", reason="no_link", evidence=[], cursor=None))
        self.assertEqual(self.page(rows + [unknown], kind="observed"),
                         dict(status="partial", reason="incomplete_link", evidence=[], cursor=None))
        with self.assertRaises(ValueError):
            self.page(rows, kind="invalid")

    def test_current_grant(self):
        other = replace(self.target, build="other")
        rows = [replace(self.first, execution=other, kind="?"), *self.rows]
        first = self.page(rows, kind="observed", execution_grants=[self.target])
        self.assertEqual(first, self.page(self.rows, kind="observed", execution_grants=[self.target]))
        with self.assertRaises(ValueError):
            self.page(rows, kind="observed", cursor=first["cursor"], execution_grants=[])
        self.assertEqual(self.page(rows, kind="observed", execution_grants=[])["status"], "restricted")
