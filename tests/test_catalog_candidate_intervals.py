"""Scope and interval boundaries for synthetic deployment proposals."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateIntervalsTest(unittest.TestCase):
    def setUp(self):
        self.visible = MappingProposal("lab", "qa", "relay", "green", "cache",
                                       ("site", "node", "a"), "inventory", 4, 8, 5)
        self.hidden = replace(self.visible, resource=("remote", "store", "b"),
                              source="private", slot="backup")

    def read(self, *rows):
        return query_mapping_candidates(
            rows, organization="lab", environment="qa", service="relay",
            deployment="green", valid_at=4, known_at=5,
            asset_grants={("lab", "qa", self.visible.resource)})

    def test_uncertain_restricted_interval_never_exposes_proposal(self):
        visible = self.read(self.visible)
        self.assertEqual(visible["status"], "candidate")
        self.assertEqual(visible["slots"]["cache"]["candidates"],
                         [dict(resource=self.visible.resource, proposals=(self.visible,))])
        for start, end in ((None, 8), (4, None), (7, 3), (2, 2), (True, 3)):
            with self.subTest(start=start, end=end):
                row = replace(self.hidden, valid_from=start, valid_until=end)
                self.assertEqual(self.read(row, self.visible),
                                 dict(visible, status="partial", reason="restricted"))
                self.assertEqual(self.read(row), dict(status="restricted", reason="restricted",
                                                      slots={}, incomplete=False))

    def test_excluded_rows_preserve_visible_result(self):
        self.assertEqual(self.read(self.visible, replace(self.hidden, valid_from=5),
                                   replace(self.hidden, valid_from=1, valid_until=4),
                                   replace(self.hidden, valid_from=None, collected_at=6),
                                   replace(self.hidden, valid_until=None, deployment="blue")),
                         self.read(self.visible))

    def test_authorized_missing_interval_is_incomplete(self):
        self.assertEqual(self.read(replace(self.visible, valid_until=None)),
                         dict(status="partial", slots={}, incomplete=True))
