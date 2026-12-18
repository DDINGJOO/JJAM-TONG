"""Compare each source's last visible proposals without resolving the slot."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestConflicts(unittest.TestCase):
    x = MappingProposal("lab", "north", "jobs", "blue", "cache",
                        ("pool", "node", "x"), "mirror", 1, 10, 3)
    y = replace(x, resource=("pool", "node", "y"))

    def read(self, *rows, report=True, **options):
        return query_mapping_candidates(
            rows, organization="lab", environment="north", service="jobs",
            deployment="blue", valid_at=5, known_at=9,
            report_latest_conflicts=report, **options)

    def test_convergence_keeps_history(self):
        rows = [self.x, replace(self.y, collected_at=9), replace(self.y, source="audit")]
        result = self.read(*rows, summarize_sources=True)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["slots"]["cache"].pop("latest_conflicts"), [])
        self.assertEqual(result, self.read(*rows, report=False, summarize_sources=True))
        earlier = self.read(*rows, proposal_source_until={"mirror": 8})
        self.assertEqual(earlier["slots"]["cache"]["latest_conflicts"], [("audit", "mirror")])

    def test_ties_duplicates_and_separate_slots(self):
        rows = [self.y, self.x, self.x, replace(self.x, source="audit"),
                replace(self.y, source="sync", collected_at=8),
                replace(self.x, source="sync", collected_at=8),
                replace(self.y, source="audit", slot="backup"),
                replace(self.y, source="audit", collected_at=10)]
        for order in (rows, reversed(rows)):
            slots = self.read(*order)["slots"]
            self.assertEqual(slots["cache"]["latest_conflicts"],
                             [("audit", "mirror"), ("audit", "sync")])
            self.assertEqual(slots["backup"]["latest_conflicts"], [])

    def test_visibility_and_incomplete_sources(self):
        hidden = replace(self.y, source="private")
        result = self.read(self.x, hidden, asset_grants={("lab", "north", self.x.resource)})
        self.assertEqual(result["reason"], "restricted")
        self.assertEqual(result["slots"], self.read(self.x)["slots"])
        self.assertEqual(self.read(hidden, asset_grants=set())["slots"], {})
        partial = self.read(self.x, replace(self.y, collected_at=None),
                            replace(self.y, source=None))
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["slots"]["cache"]["latest_conflicts"], [])
        self.assertEqual(self.read()["status"], "unknown")
        with self.assertRaises(ValueError):
            self.read(report=1)
