"""Synthetic paired version and reference queries for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence


class AgentVersionRefsTest(unittest.TestCase):
    scope = Scope("orbit", "test", "index", "run-5", 2)
    first = dict(scope=scope, source="store", originalRef="A", version="1", collectedAt=3)
    second = dict(first, originalRef="B", version="2", collectedAt=4)
    pairs = frozenset({("1", "A"), ("2", "B")})

    def query(self, rows, pairs=pairs, **options):
        return query_agent_evidence(rows, {self.scope: True}, self.scope,
                                    coverage="complete", expected_version_refs=pairs, **options)

    def test_crossed_pairs_do_not_take_slots(self):
        rows = [dict(self.first, version="2"), dict(self.second, version="1"),
                self.first, self.second]
        result = self.query(rows, limit=2)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["gaps"], ["version-mismatch"])
        self.assertEqual([(r["version"], r["originalRef"]) for r in result["records"]],
                         [("1", "A"), ("2", "B")])

    def test_intersection_with_reference_and_version_filters(self):
        rows = [self.first, self.second, dict(self.second, originalRef="C")]
        for options in (dict(expected_ref="B"), dict(expected_refs={"B", "C"})):
            result = self.query(rows, expected_version="2", **options)
            self.assertEqual(result["status"], "complete")
            self.assertEqual([r["originalRef"] for r in result["records"]], ["B"])
        for options in (dict(expected_version="1"), dict(expected_versions={"1", "3"})):
            result = self.query(rows, **options)
            self.assertEqual(result["gaps"], ["version-mismatch"])
            self.assertEqual([r["originalRef"] for r in result["records"]], ["A"])
        self.assertEqual(self.query(rows, expected_ref="C")["status"], "no-data")

    def test_many_to_many_pairs_share_one_limit(self):
        rows = [self.first, self.second, dict(self.first, version="2", collectedAt=5)]
        result = self.query(rows, {("1", "A"), ("2", "B"), ("2", "A")},
                            newest_first=True, limit=2)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual([r["collectedAt"] for r in result["records"]], [5, 4])

    def test_incomplete_origin_is_partial(self):
        for field in ("version", "originalRef"):
            with self.subTest(field=field):
                result = self.query([dict(self.first, **{field: None})])
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["gaps"], ["missing-origin"])
                self.assertEqual(result["records"], [])

    def test_authorization_then_validation_before_scan(self):
        self.assertEqual(query_agent_evidence(None, {}, self.scope, expected_version_refs=set()),
                         {"status": "authorization-restricted", "records": []})
        for pairs in (set(), frozenset(), [("1", "A")], {"1": "A"}, {"1A"}, {("1",)},
                      {("1", "A", "X")}, {(1, "A")}, {("1", None)}, {(" ", "A")},
                      {("1", "A"), ("2", "")}):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.query(None, pairs)
