"""Distinguish the last visible suggestions per source and mapping slot."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestSupport(unittest.TestCase):
    a = MappingProposal("group", "dev", "queue", "green", "disk",
                        ("site", "volume", "a"), "inventory", 0, 15, 2)
    b = replace(a, resource=("site", "volume", "b"), collected_at=5)

    def query(self, rows, report=True, **kwargs):
        return query_mapping_candidates(
            rows, organization="group", environment="dev", service="queue",
            deployment="green", valid_at=4, known_at=8,
            report_latest_support=report, **kwargs)

    def test_latest_is_local_to_each_slot_and_source(self):
        rows = [self.a, self.b, self.b, replace(self.a, source="audit"),
                replace(self.b, source="sync"), replace(self.a, source="sync", collected_at=5),
                replace(self.a, slot="spare", collected_at=8), replace(self.a, collected_at=9)]
        for order in (rows, rows[::-1]):
            result = self.query(order, report_latest_conflicts=True)
            disk = result["slots"]["disk"]
            self.assertEqual(disk["status"], "conflict")
            by_asset = {c["resource"]: (c.pop("latest_sources"), c.pop("historical_only_sources"))
                        for c in disk["candidates"]}
            self.assertEqual(by_asset, {self.a.resource: (["audit", "sync"], ["inventory"]),
                                        self.b.resource: (["inventory", "sync"], [])})
            spare = result["slots"]["spare"]["candidates"][0]
            self.assertEqual(spare.pop("latest_sources"), ["inventory"])
            self.assertEqual(spare.pop("historical_only_sources"), [])
            self.assertEqual(result, self.query(order, False, report_latest_conflicts=True))

    def test_hidden_and_filtered_rows_cannot_displace_a_candidate(self):
        rows = [self.a, self.b]
        visible = self.query([self.a])["slots"]
        limited = self.query(rows, asset_grants={("group", "dev", self.a.resource)})
        self.assertEqual(limited["reason"], "restricted")
        self.assertEqual(limited["slots"], visible)
        self.assertEqual(self.query(rows, proposal_source_until={"inventory": 4})["slots"], visible)
        partial = self.query([self.a, replace(self.b, collected_at=None)])
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["slots"], visible)
        self.assertEqual(self.query([])["status"], "unknown")
        with self.assertRaises(ValueError):
            self.query(rows, 1)
