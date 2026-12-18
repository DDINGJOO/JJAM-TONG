"""Source-specific original version sets at a synthetic build point for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceVersionSetsTest(unittest.TestCase):
    scope = Scope("island", "west", "harbor", "b9", 12)
    tide = dict(scope=scope, source="tide", originalRef="a", version="R1", collectedAt=10)
    wind = dict(tide, source="wind", originalRef="b", version="r1")
    versions = {"tide": {"R1", "R2"}, "wind": frozenset({"r1", "r2"})}

    def read(self, rows, versions, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"tide": "complete", "wind": "complete"},
                                   source_version_sets=versions, **options)

    def test_crossed_versions_do_not_consume_limits_and_late_gaps_survive(self):
        rows = [dict(self.tide, version="r1"), self.tide, dict(self.tide, version="R2"),
                self.wind, dict(self.wind, version="R2"), dict(self.wind, version=None)]
        groups = self.read(rows, self.versions, limit=2,
                           source_limits={"tide": 2, "wind": 1})["sources"]
        for key, expected in (("tide", ["R1", "R2"]), ("wind", ["r1"])):
            self.assertEqual(groups[key]["status"], "partial")
            self.assertEqual([row["version"] for row in groups[key]["records"]], expected)
        self.assertEqual(groups["tide"]["gaps"], ["version-mismatch"])
        self.assertEqual(groups["wind"]["gaps"], ["missing-origin", "version-mismatch"])

    def test_single_version_and_set_must_both_match(self):
        rows = [self.tide, dict(self.tide, version="R2"), self.wind]
        groups = self.read(rows, self.versions, limit=1,
                           source_versions={"tide": "R2", "wind": "r1"})["sources"]
        self.assertEqual([row["version"] for row in groups["tide"]["records"]], ["R2"])
        self.assertEqual(groups["tide"]["gaps"], ["version-mismatch"])
        self.assertEqual(groups["wind"]["status"], "complete")
        disjoint = self.read([self.wind], dict(self.versions, wind={"r2"}),
                             source_versions={"tide": "R2", "wind": "r1"})["sources"]["wind"]
        self.assertEqual(disjoint["records"], [])
        self.assertEqual(disjoint["status"], "partial")
        self.assertEqual(disjoint["gaps"], ["version-mismatch"])

    def test_grants_precede_validation(self):
        for versions in ({"tide": {"R1"}}, {"tide": {"R1"}, "wind": set()}):
            result = self.read([self.wind, self.tide], versions, source_grants={"tide": True})
            self.assertEqual(list(result["sources"]), ["tide"])
            self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(self.read(None, {}, source_grants={}),
                         {"status": "authorization-restricted", "records": []})

    def test_bad_or_missing_sets_fail_before_scanning(self):
        invalid = [{"R1"}, {"tide": {"R1"}}]
        invalid.extend(dict(self.versions, wind=value)
                       for value in (None, "r1", ["r1"], set(), {"r1", " "}, {1}))
        for versions in invalid:
            with self.subTest(versions=versions), self.assertRaises(ValueError):
                self.read(None, versions)
