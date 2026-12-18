import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


class RolloutPairsTest(unittest.TestCase):
    pairs = {("east", "r2"), ("west", "r1")}

    def setUp(self):
        self.rows = [
            Link(Execution("org", "stage", "cart", b, d, ("eks", "cluster", "pod")),
                 "observed", "runtime", 1, 8, 4)
            for d in ("east", "west") for b in ("r1", "r2")
        ]

    def page(self, pairs=pairs, **options):
        return query_workload_page(iter(self.rows), organization="org", environment="stage",
                                   service="cart", valid_at=3, known_at=5, grant_revision="v",
                                   limit=1, deployment_builds=pairs, **options)

    def test_pair_paging(self):
        first = self.page()
        self.assertEqual(first["evidence"], self.rows[1:2])
        self.assertEqual(first["reason"], "query_limit")
        cursor = first["cursor"]
        self.assertEqual(self.page(frozenset(reversed(sorted(self.pairs))), cursor=cursor),
                         dict(status="match", reason=None, evidence=self.rows[2:3], cursor=None))
        with self.assertRaises(ValueError):
            self.page(self.pairs | {("absent", "r3")}, cursor=cursor)

    def test_intersection_and_grants(self):
        self.assertEqual(self.page(build="r1")["evidence"], self.rows[2:3])
        self.assertEqual(self.page(build="r1", deployment="east")["status"], "unknown")
        self.assertEqual(self.page(execution_grants=[self.rows[0].execution])["status"], "restricted")
        self.assertEqual(self.page(execution_grants=[self.rows[2].execution])["evidence"],
                         self.rows[2:3])

    def test_only_compatible_missing_values_leave_gaps(self):
        row = self.rows[0]
        self.rows = [replace(row, execution=replace(row.execution, deployment=""))]
        self.assertEqual(self.page(deployment="east")["status"], "unknown")
        self.assertEqual(self.page()["reason"], "incomplete_link")
        self.rows = [replace(row, execution=replace(row.execution, build=None))]
        self.assertEqual(self.page()["reason"], "incomplete_link")
        self.assertEqual(self.page(build="r1")["status"], "unknown")

    def test_invalid_pairs(self):
        for value in (None, set(), list(self.pairs), {"ab"}, {("x",)}, {("x", " ")}, {(2, "b")}):
            with self.assertRaises(ValueError):
                self.page(value)
