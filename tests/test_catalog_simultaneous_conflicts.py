"""Only distinct visible assets at the same source tick can disagree."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class SimultaneousConflicts(unittest.TestCase):
    a = MappingProposal("lab", "west", "queue", "night", "disk",
                        ("pool", "disk", "x"), "sync", 1, 10, 4)
    b = replace(a, resource=("pool", "disk", "y"))

    def read(self, *rows, report=True, **options):
        return query_mapping_candidates(
            rows, organization="lab", environment="west", service="queue",
            deployment="night", valid_at=5, known_at=8,
            report_simultaneous_conflicts=report, **options)

    def test_sorted_pairs_survive_later_observations(self):
        rows = [replace(row, source=source, collected_at=tick)
                for source, tick in (("sync", 8), ("sync", 4), ("audit", 7))
                for row in (self.b, self.a, self.b)]
        rows.append(replace(self.a, source="audit", collected_at=8))
        options = dict(summarize_sources=True, report_source_conflicts=True)
        result = self.read(*rows, **options)
        slot = result["slots"]["disk"]
        self.assertEqual(slot.pop("simultaneous_conflicts"),
                         [("audit", 7), ("sync", 4), ("sync", 8)])
        self.assertEqual(slot["conflicting_sources"], ["audit", "sync"])
        self.assertEqual(result, self.read(*rows, report=False, **options))
        filtered = self.read(*rows, collected_since=4, proposal_sources={"sync"})
        self.assertEqual(filtered["slots"]["disk"]["simultaneous_conflicts"], [("sync", 8)])

    def test_separate_times_slots_and_sources(self):
        result = self.read(self.a, self.a, replace(self.b, collected_at=5),
                           replace(self.b, slot="archive"), replace(self.b, source="audit"))
        self.assertEqual(result["status"], "conflict")
        for slot in result["slots"].values():
            self.assertEqual(slot["simultaneous_conflicts"], [])

    def test_hidden_and_incomplete(self):
        visible = {("lab", "west", self.a.resource)}
        result = self.read(self.a, self.b, asset_grants=visible)
        self.assertEqual(result["reason"], "restricted")
        self.assertEqual(result["slots"], self.read(self.a)["slots"])
        self.assertEqual(self.read(self.b, asset_grants=set())["slots"], {})
        partial = self.read(self.a, replace(self.b, collected_at=None),
                            replace(self.b, environment="east"), replace(self.b, valid_until=5))
        self.assertEqual(partial["status"], "partial")
        self.assertTrue(partial["incomplete"])
        self.assertEqual(partial["slots"]["disk"]["simultaneous_conflicts"], [])

    def test_empty_and_invalid(self):
        self.assertEqual(self.read()["status"], "unknown")
        with self.assertRaises(ValueError):
            self.read(report=1)
