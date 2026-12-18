"""Select exact evidence kind and collection tick pairs per source for #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceKindCollectionsTest(unittest.TestCase):
    scope = Scope("coast", "lab", "tide", "r5", 10)
    pairs = {"east": {("observed", 2), ("candidate", 8)},
             "west": frozenset({("observed", 8)})}

    def rows(self):
        return [dict(scope=self.scope, source=source, originalRef="shared", version="v2",
                     kind=kind, collectedAt=tick)
                for source in self.pairs for kind in ("observed", "candidate") for tick in (8, 2)]

    def read(self, rows, pairs, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage=dict.fromkeys(self.pairs, "complete"),
                                   source_kind_collections=pairs, **options)

    def test_crossed_pairs_excluded_before_ordering_and_limits(self):
        groups = self.read(self.rows(), self.pairs, newest_first=True, include_kind=True,
                           source_limits={"east": 1, "west": 1})["sources"]
        for source, kind, status in (("east", "candidate", "truncated"),
                                     ("west", "observed", "complete")):
            self.assertEqual(groups[source]["status"], status)
            self.assertEqual([(r["kind"], r["collectedAt"]) for r in groups[source]["records"]],
                             [(kind, 8)])

    def test_existing_filters_intersect_without_projecting_kind(self):
        result = self.read(self.rows(), self.pairs, expected_kind="observed",
                           source_ref_collections={"east": {("shared", 8)}, "west": {("shared", 2)}})
        self.assertEqual(result["status"], "no-data")
        for group in result["sources"].values():
            self.assertEqual(group["records"], [])

    def test_missing_fields_and_denied_source(self):
        rows = self.rows()
        del rows[0]["kind"]
        del rows[1]["collectedAt"]
        result = self.read(rows, {"east": {("observed", 2)}}, source_grants={"east": True})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["east"])
        east = result["sources"]["east"]
        self.assertEqual(east["status"], "partial")
        self.assertEqual(east["records"], [])
        self.assertCountEqual(east["gaps"], ["kind-unknown", "freshness-unknown"])

    def test_no_grants_precede_validation_and_scan(self):
        self.assertEqual(self.read(None, set(), source_grants={}),
                         {"status": "authorization-restricted", "records": []})

    def test_invalid_pairs_fail_before_scan(self):
        invalid = [{("observed", 2)}, {"east": self.pairs["east"]}]
        invalid.extend(dict(self.pairs, west=value) for value in
                       (set(), [("observed", 8)], {("observed",)}, {("other", 8)},
                        {("observed", True)}, {("observed", 8.0)}))
        for pairs in invalid:
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.read(None, pairs)
