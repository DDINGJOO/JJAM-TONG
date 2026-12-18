"""Exact per-source evidence triples for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentKindVersionRefsTest(unittest.TestCase):
    scope = Scope("lab", "sandbox", "dispatch", "b7", 9)
    crossed = dict(scope=scope, source="alpha", kind="observed", version="v1",
                   originalRef="A", collectedAt=9)
    triples = {"alpha": {("observed", "v1", "B"), ("observed", "v2", "A"),
                         ("candidate", "v1", "A")},
               "beta": frozenset({("observed", "v1", "A")})}

    def read(self, rows, triples=triples, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"alpha": "complete", "beta": "complete"},
                                   source_kind_version_refs=triples, **options)

    def test_all_pairs_match_but_triple_does_not(self):
        self.assertEqual(self.read([self.crossed])["status"], "no-data")
        rows = [self.crossed, dict(self.crossed, originalRef="B", collectedAt=2),
                dict(self.crossed, source="beta")]
        for newest in (False, True):
            result = self.read(rows, limit=1, newest_first=newest, source_include_kind={"beta": True})
            self.assertEqual(result["status"], "complete")
            alpha = result["sources"]["alpha"]["records"]
            self.assertEqual([record["originalRef"] for record in alpha], ["B"])
            self.assertNotIn("kind", alpha[0])
            self.assertEqual(result["sources"]["beta"]["records"][0]["kind"], "observed")

    def test_intersection_and_truncation(self):
        rows = [dict(self.crossed, version="v2"), dict(self.crossed, kind="candidate")]
        self.assertEqual(self.read(rows, limit=1)["status"], "truncated")
        self.assertEqual(self.read(rows, source_refs={"alpha": "B", "beta": "A"})["status"],
                         "no-data")

    def test_missing_fields_and_restrictions(self):
        rows = [dict(self.crossed, kind=None), dict(self.crossed, version=None),
                dict(self.crossed, originalRef=None), dict(self.crossed, source="beta")]
        result = self.read(rows, {"alpha": self.triples["alpha"]}, source_grants={"alpha": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["alpha"])
        alpha = result["sources"]["alpha"]
        self.assertEqual(alpha["status"], "partial")
        self.assertEqual(alpha["gaps"], ["kind-unknown", "missing-origin"])
        self.assertEqual(alpha["records"], [])
        self.assertEqual(self.read(None, [], source_grants={})["status"], "authorization-restricted")

    def test_invalid_triples_rejected_before_scan(self):
        for value in (set(), [("observed", "v1", "A")], {"abc"}, {("observed", "v1")},
                      {("other", "v1", "A")}, {("candidate", " ", "A")}, {("observed", "v2", 3)}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(None, dict(self.triples, beta=value))
        for mapping in ([], {"alpha": self.triples["alpha"]}):
            with self.assertRaises(ValueError):
                self.read(None, mapping)
