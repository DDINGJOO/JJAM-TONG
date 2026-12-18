"""Visibility of synthetic proposals before slot resolution (BDD-CAT-003/006)."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateGrantsTest(unittest.TestCase):
    def setUp(self):
        self.one = MappingProposal("lab", "east", "queue", "blue", "writer",
                                   ("site", "db", "7"), "scan", 3, 9, 5)
        self.two = replace(self.one, resource=("cloud", "db", "7"), source="private")
        self.grant = ("lab", "east", self.one.resource)

    def read(self, *rows, grants):
        return query_mapping_candidates(rows, organization="lab", environment="east",
                                        service="queue", deployment="blue", valid_at=4,
                                        known_at=5, asset_grants=grants)

    def test_conflict_only_for_visible_alternatives(self):
        both = {self.grant, ("lab", "east", self.two.resource)}
        result = self.read(self.one, self.two, grants=both)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["slots"]["writer"]["status"], "conflict")
        visible = self.read(self.one, grants={self.grant})
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(visible["slots"]["writer"]["candidates"],
                         [dict(resource=self.one.resource, proposals=(self.one,))])
        expected = dict(visible, status="partial", reason="restricted")
        self.assertEqual(self.read(self.one, self.two, grants={self.grant}), expected)
        hidden = replace(self.two, slot="secret", source="", collected_at=None)
        self.assertEqual(self.read(hidden, self.one, self.two, grants={self.grant}), expected)
        self.assertTrue(self.read(self.one, hidden, grants=both)["incomplete"])

    def test_revocation_and_scope(self):
        for grants in (set(), None, {("lab", "west", self.one.resource)},
                       {("other", "east", self.one.resource)}):
            self.assertEqual(self.read(self.one, self.two, grants=grants),
                             dict(status="restricted", reason="restricted",
                                  slots={}, incomplete=False))

    def test_unrelated_or_future_rows_do_not_signal_restriction(self):
        self.assertEqual(self.read(replace(self.two, collected_at=6),
                                   replace(self.two, valid_until=4),
                                   replace(self.two, environment="west"), grants=set()),
                         dict(status="unknown", slots={}, incomplete=False))
