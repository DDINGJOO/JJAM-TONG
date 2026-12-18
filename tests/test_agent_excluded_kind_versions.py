"""Source-specific exclusions across original references (#14)."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentExcludedKindVersionsTest(unittest.TestCase):
    scope = Scope("oak", "lab", "index", "b3", 9)
    row = dict(scope=scope, source="feed", kind="observed", version="a",
               originalRef="X", collectedAt=8)
    excluded = {"feed": frozenset({("observed", "a"), ("candidate", "b")})}

    def read(self, rows, excluded=excluded, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"feed": "complete", "mirror": "complete"},
                                   source_excluded_kind_versions=excluded, **options)

    def test_crossed_pairs_survive_across_references_before_limit(self):
        rows = [self.row, dict(self.row, originalRef="Y"), dict(self.row, source="mirror"),
                dict(self.row, kind="candidate", collectedAt=5),
                dict(self.row, version="b", collectedAt=4)]
        result = self.read(rows, newest_first=True, limit=2, include_kind=True)
        self.assertEqual(result["status"], "complete")
        sources = result["sources"]
        self.assertEqual([(r["kind"], r["version"]) for r in sources["feed"]["records"]],
                         [("candidate", "a"), ("observed", "b")])
        self.assertEqual(sources["mirror"]["records"][0]["originalRef"], "X")

    def test_combined_filters_and_empty_result(self):
        rows = [self.row, dict(self.row, version="b", originalRef="Y"), dict(self.row, kind="candidate")]
        result = self.read(rows, source_kind_sets={"feed": {"observed"}, "mirror": {"candidate"}},
                           source_excluded_kind_refs={"feed": {("observed", "Y")}})
        self.assertEqual(result["status"], "no-data")
        self.assertEqual(self.read([self.row])["status"], "no-data")
        self.assertEqual(self.read([self.row], {})["status"], "complete")

    def test_incomplete_origins_and_restricted_sources(self):
        for field, value in (("kind", []), ("version", None), ("originalRef", " "), ("source", None)):
            rows = [dict(self.row, **{field: value}), dict(self.row, version="c")]
            result = self.read(rows, dict(self.excluded, mirror=[]), source_grants={"feed": True})
            self.assertEqual(result["gaps"], ["authorization-restricted"])
            self.assertEqual(list(result["sources"]), ["feed"])
            feed = result["sources"]["feed"]
            self.assertEqual(feed["status"], "partial")
            self.assertEqual(feed["gaps"], ["kind-unknown" if field == "kind" else "missing-origin"])
            self.assertEqual(len(feed["records"]), 1)
            self.assertNotIn("kind", feed["records"][0])
        self.assertEqual(self.read(None, [], source_grants={})["status"], "authorization-restricted")

    def test_invalid_pairs_fail_before_scan(self):
        for value in ([], {"feed": set()}, {"feed": [("observed", "a")]},
                      {"feed": {("candidate",)}}, {"feed": {("unknown", "a")}},
                      {"feed": {("observed", " ")}}, {"feed": {("candidate", 2)}}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(None, value)
