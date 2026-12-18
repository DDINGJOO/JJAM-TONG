"""Per-source exclusions for previously seen original versions (#14)."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceExcludedVersionRefsTest(unittest.TestCase):
    scope = Scope("orbit", "lab", "index", "build-9", 6)
    row = dict(scope=scope, source="feed", version="1", originalRef="A", collectedAt=5)
    seen = {"feed": frozenset({("1", "A"), ("2", "B")})}

    def read(self, rows, excluded=seen, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"feed": "complete", "archive": "complete"},
                                   source_excluded_version_refs=excluded, **options)

    def test_exact_pairs_before_order_and_limit_only_for_listed_source(self):
        rows = [self.row, dict(self.row, version="2", originalRef="B"),
                dict(self.row, version="2", collectedAt=3), dict(self.row, source="archive")]
        for newest in (False, True):
            result = self.read(rows, limit=1, newest_first=newest)
            self.assertEqual(result["status"], "complete")
            for key, version in (("feed", "2"), ("archive", "1")):
                records = result["sources"][key]["records"]
                self.assertEqual([(r["version"], r["originalRef"]) for r in records],
                                 [(version, "A")])

    def test_exclusions_intersect_with_selection_and_can_leave_no_data(self):
        rows = [self.row, dict(self.row, originalRef="B"), dict(self.row, source="archive")]
        result = self.read(rows, {"feed": {("1", "A")}, "archive": {("1", "A")}},
                           source_refs={"feed": "A", "archive": "A"})
        self.assertEqual(result["status"], "no-data")
        self.assertEqual(self.read(rows, {})["status"], "complete")

    def test_missing_origin_stays_visible_and_denied_entries_are_ignored(self):
        for field, value in (("version", None), ("originalRef", []), ("source", "")):
            result = self.read([self.row, dict(self.row, **{field: value})],
                               dict(self.seen, archive=[]), source_grants={"feed": True})
            self.assertEqual(result["gaps"], ["authorization-restricted"])
            self.assertEqual(list(result["sources"]), ["feed"])
            self.assertEqual(result["sources"]["feed"]["gaps"], ["missing-origin"])
            self.assertEqual(result["sources"]["feed"]["records"], [])
        self.assertEqual(self.read(None, [], source_grants={})["status"], "authorization-restricted")

    def test_invalid_exclusions_fail_before_scan(self):
        for excluded in ([], {"feed": set()}, {"feed": [("1", "A")]},
                         {"feed": {("1",)}}, {"feed": {(" ", "A")}}, {"feed": {("1", 3)}}):
            with self.subTest(excluded=excluded), self.assertRaises(ValueError):
                self.read(None, excluded)
