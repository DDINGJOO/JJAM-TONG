"""Compare visible proposal sets without inferring resource deletion."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestChanges(unittest.TestCase):
    a = MappingProposal("team", "west", "mail", "live", "store",
                        ("cloud", "disk", "a"), "inventory", 1, 20, 4)
    b = replace(a, resource=("cloud", "disk", "b"))
    c = replace(a, resource=("site", "disk", "a"), collected_at=7)

    def read(self, *rows, report=True, **options):
        return query_mapping_candidates(
            rows, organization="team", environment="west", service="mail",
            deployment="live", valid_at=6, known_at=9,
            report_latest_changes=report, **options)

    def test_last_two_distinct_ticks_preserve_ties_and_existing_verdict(self):
        rows = [replace(self.c, collected_at=1), self.a, self.b, self.b,
                replace(self.b, collected_at=7), self.c, self.c,
                replace(self.a, collected_at=10)]
        for order in (rows, rows[::-1]):
            result = self.read(*order, report_latest_conflicts=True)
            change = result["slots"]["store"].pop("latest_changes")
            self.assertEqual(change, {"inventory": dict(
                previous_at=4, latest_at=7, added=[self.c.resource], removed=[self.a.resource])})
            self.assertEqual(result, self.read(*order, report=False, report_latest_conflicts=True))

    def test_same_set_and_insufficient_history_are_distinct(self):
        rows = [self.a, replace(self.a, collected_at=8), replace(self.c, source="audit"),
                replace(self.c, slot="other")]
        slots = self.read(*rows)["slots"]
        changes = slots["store"]["latest_changes"]
        self.assertEqual(changes["inventory"], dict(
            previous_at=4, latest_at=8, added=[], removed=[]))
        single = dict(previous_at=None, latest_at=7, added=None, removed=None)
        self.assertEqual(changes["audit"], single)
        self.assertEqual(slots["other"]["latest_changes"], {"inventory": single})

    def test_only_permitted_complete_proposals_in_window(self):
        grants = {("team", "west", self.a.resource)}
        result = self.read(self.a, self.c, asset_grants=grants)
        self.assertEqual(result["reason"], "restricted")
        self.assertEqual(result["slots"], self.read(self.a)["slots"])
        self.assertEqual(self.read(self.c, asset_grants=grants)["slots"], {})
        partial = self.read(self.a, replace(self.c, collected_at=None),
                            replace(self.b, source=None), self.c,
                            proposal_source_until={"inventory": 6})
        self.assertTrue(partial["incomplete"])
        self.assertEqual(partial["slots"], self.read(self.a)["slots"])
        self.assertEqual(self.read()["status"], "unknown")
        with self.assertRaises(ValueError):
            self.read(report=1)
