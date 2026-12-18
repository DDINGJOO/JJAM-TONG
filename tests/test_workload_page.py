import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload, query_workload_page


class WorkloadPageTest(unittest.TestCase):
    def setUp(self):
        self.args = dict(organization="a", environment="east", service="mail",
                         valid_at=4, known_at=6, grant_revision="g1", limit=2)
        self.rows = [Link(Execution("a", "east", "mail", key, key, ("eks", "c", key)),
                          "observed", "inventory", 4, 8, 6) for key in "abc"]

    def test_filter_before_limit(self):
        a, b, c = self.rows
        for field in ("organization", "environment", "service"):
            other = replace(c, execution=replace(c.execution, **{field: "other"}))
            result = query_workload_page([a, other, replace(c, collected_at=7),
                                          replace(c, valid_from=1, valid_until=4), b], **self.args)
            self.assertEqual(dict(status="match", evidence=[a, b], cursor=None,
                                  reason=None), result)

    def test_exact_execution_still_requires_observation(self):
        a, b, _ = self.rows
        declared = replace(a, kind="declared")
        result = query_workload([declared, b], a.execution, valid_at=4, known_at=6)
        self.assertEqual("declaration_only", result["reason"])
        self.assertEqual([declared], result["evidence"])
        self.assertEqual("match", query_workload([a], a.execution, valid_at=4, known_at=6)["status"])

    def test_resume(self):
        page = query_workload_page(self.rows, **self.args)
        self.assertEqual(("partial", "query_limit", self.rows[:2]),
                         (page["status"], page["reason"], page["evidence"]))
        rest = query_workload_page(iter(self.rows), cursor=page["cursor"], **self.args)
        self.assertEqual(self.rows[2:], rest["evidence"])
        self.assertIsNone(rest["cursor"])
        self.assertEqual("match", rest["status"])

    def test_reject_changed_context(self):
        token = query_workload_page(self.rows, **self.args)["cursor"]
        for change in [dict(grant_revision="g2"), dict(valid_at=5), dict(known_at=7),
                       dict(limit=1), dict(service="other")]:
            with self.assertRaises(ValueError):
                query_workload_page(self.rows, cursor=token, **dict(self.args, **change))
        with self.assertRaises(ValueError):
            query_workload_page(self.rows[::-1], cursor=token, **self.args)

    def test_unknown_partial_and_invalid(self):
        self.assertEqual("unknown", query_workload_page([], **self.args)["status"])
        bad = replace(self.rows[0], source="")
        page = query_workload_page([bad] + self.rows[:2], **self.args)
        self.assertEqual(("partial", "incomplete_link"), (page["status"], page["reason"]))
        with self.assertRaises(ValueError):
            query_workload_page([], **dict(self.args, limit=True))
