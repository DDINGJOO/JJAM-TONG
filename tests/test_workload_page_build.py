import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class BuildPageTest(unittest.TestCase):
    def setUp(self):
        self.target = Execution("guild", "blue", "jobs", "observed", "roll", ("eks", "c", "uid"))
        self.other = replace(self.target, build="prior")
        self.first = Link(self.target, "observed", "monitor", 2, 9, 4)
        self.last = replace(self.first, source="registry")
        self.old = replace(self.first, execution=self.other)
        self.rows = [self.old, replace(self.first, kind="declared"), self.first, self.last]

    def page(self, rows, **opts):
        return query_workload_page(iter(rows), organization="guild", environment="blue",
                                   service="jobs", valid_at=3, known_at=4, grant_revision="r",
                                   limit=1, **opts)

    def test_rollout(self):
        self.assertEqual(self.page(self.rows)["evidence"], [self.old])
        opts = dict(build="observed", kind="observed")
        first = self.page(self.rows, **opts)
        self.assertEqual(first["evidence"], [self.first])
        self.assertEqual(first["reason"], "query_limit")
        self.assertEqual(self.page(self.rows, cursor=first["cursor"], **opts),
                         dict(status="match", reason=None, evidence=[self.last], cursor=None))

    def test_cursor_conditions_even_with_identical_rows(self):
        rows = [self.first, self.last]
        cursor = self.page(rows, build="observed")["cursor"]
        for opts in ({}, dict(kind="observed"), dict(build="observed", kind="observed"),
                     dict(build="prior")):
            with self.assertRaises(ValueError):
                self.page(rows, cursor=cursor, **opts)

    def test_gaps_and_grants(self):
        for build in (None, "", " ", 12):
            with self.assertRaises(ValueError):
                self.page(self.rows, build=build)
        missing = replace(self.first, execution=replace(self.target, build=""))
        self.assertEqual(self.page([missing], build="prior")["status"], "partial")
        self.assertEqual(self.page(self.rows, build="absent")["status"], "unknown")
        cursor = self.page(self.rows, build="observed", execution_grants=[self.target])["cursor"]
        opts = dict(build="observed", execution_grants=[self.other])
        self.assertEqual(self.page(self.rows, **opts)["status"], "restricted")
        with self.assertRaises(ValueError):
            self.page(self.rows, cursor=cursor, **opts)
