"""Select exact original version and collection tick pairs per source for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceVersionCollectionsTest(unittest.TestCase):
    scope = Scope("ridge", "lab", "weather", "r3", 12)
    pairs = {"wind": {("v1", 3), ("v2", 9)}, "rain": frozenset({("v1", 9)})}

    def rows(self):
        return [dict(scope=self.scope, source=source, originalRef="shared",
                     version=version, collectedAt=tick)
                for source in self.pairs for version in ("v1", "v2") for tick in (9, 3)]

    def read(self, rows, pairs, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=dict.fromkeys(self.pairs, "complete"),
                                   source_version_collections=pairs, **options)

    def test_pairs_stay_together_within_each_source(self):
        groups = self.read(self.rows(), self.pairs)["sources"]
        for source, pairs in self.pairs.items():
            self.assertEqual(groups[source]["status"], "complete")
            self.assertCountEqual([(r["version"], r["collectedAt"])
                                   for r in groups[source]["records"]], pairs)

    def test_filter_precedes_ordering_and_limit(self):
        groups = self.read(self.rows(), self.pairs, newest_first=True,
                           source_limits={"wind": 1, "rain": 1})["sources"]
        self.assertEqual(groups["wind"]["status"], "truncated")
        self.assertEqual(groups["rain"]["status"], "complete")
        self.assertEqual([(r["version"], r["collectedAt"]) for r in groups["wind"]["records"]],
                         [("v2", 9)])

    def test_empty_intersection_with_tick_filter(self):
        result = self.read(self.rows(), self.pairs, source_collection_ticks={"wind": {5}, "rain": {3}})
        self.assertEqual(result["status"], "no-data")
        for group in result["sources"].values():
            self.assertEqual(group["records"], [])

    def test_missing_fields_and_denied_source(self):
        rows = self.rows()
        del rows[0]["version"]
        del rows[1]["collectedAt"]
        result = self.read(rows, {"wind": {("v1", 3)}}, source_grants={"wind": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["wind"])
        wind = result["sources"]["wind"]
        self.assertEqual(wind["status"], "partial")
        self.assertEqual(wind["records"], [])
        self.assertCountEqual(wind["gaps"], ["missing-origin", "freshness-unknown"])

    def test_no_grants_precede_validation_and_scan(self):
        self.assertEqual(self.read(None, set(), source_grants={}),
                         {"status": "authorization-restricted", "records": []})

    def test_invalid_pairs_fail_before_scan(self):
        invalid = [{("v1", 3)}, {"rain": self.pairs["rain"]}]
        invalid.extend(dict(self.pairs, wind=value) for value in
                       (set(), [("v1", 3)], {("v1",)}, {(" ", 3)}, {(1, 3)},
                        {("v1", True)}, {("v1", 3.0)}))
        for pairs in invalid:
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
