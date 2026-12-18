"""Compare visible asset sets independently for each mapping slot."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestDisjoint(unittest.TestCase):
    a = MappingProposal("lab", "north", "jobs", "blue", "cache",
                        ("pool", "node", "a"), "mirror", 1, 10, 3)
    b = replace(a, resource=("pool", "node", "b"))
    c = replace(a, resource=("pool", "node", "c"))

    def read(self, *rows, report=True, **options):
        return query_mapping_candidates(
            rows, organization="lab", environment="north", service="jobs",
            deployment="blue", valid_at=5, known_at=9,
            report_latest_disjoint=report, **options)

    def test_partial_overlap_ties_and_separate_slots(self):
        rows = [self.a, self.b, self.a, replace(self.b, source="audit"),
                replace(self.c, source="sync"), replace(self.c, slot="backup")]
        for order in (rows, reversed(rows)):
            result = self.read(*order, report_latest_conflicts=True)
            cache = result["slots"]["cache"]
            self.assertEqual(cache["latest_disjoint"], [("audit", "sync"), ("mirror", "sync")])
            self.assertEqual(cache["latest_conflicts"],
                             [("audit", "mirror"), ("audit", "sync"), ("mirror", "sync")])
            self.assertEqual(result["slots"]["backup"]["latest_disjoint"], [])
            self.assertEqual(result["status"], "conflict")

    def test_historical_overlap_and_future_convergence(self):
        rows = [self.a, replace(self.b, collected_at=8),
                replace(self.a, source="audit", collected_at=6),
                replace(self.a, collected_at=10)]
        result = self.read(*rows)
        self.assertEqual(result["slots"]["cache"].pop("latest_disjoint"), [("audit", "mirror")])
        self.assertEqual(result, self.read(*rows, report=False))
        earlier = self.read(*rows, proposal_source_until={"mirror": 7})
        self.assertEqual(earlier["slots"]["cache"]["latest_disjoint"], [])

    def test_restricted_and_missing(self):
        hidden = replace(self.b, source="private")
        result = self.read(self.a, hidden, asset_grants={("lab", "north", self.a.resource)})
        self.assertEqual(result["reason"], "restricted")
        self.assertEqual(result["slots"], self.read(self.a)["slots"])
        self.assertEqual(self.read(hidden, asset_grants=set())["slots"], {})
        partial = self.read(self.a, replace(hidden, collected_at=None), replace(self.b, source=None))
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["slots"]["cache"]["latest_disjoint"], [])

    def test_empty_and_invalid(self):
        self.assertEqual(self.read()["status"], "unknown")
        with self.assertRaises(ValueError):
            self.read(report=1)
