from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class LatestCommon(unittest.TestCase):
    a = MappingProposal("lab", "west", "queue", "green", "main",
                        ("rack", "disk", "a"), "scan", 1, 12, 5)
    b = replace(a, resource=("rack", "disk", "b"))
    c = replace(a, resource=("rack", "disk", "c"))

    def read(self, *rows, report=True, **options):
        return query_mapping_candidates(
            rows, organization="lab", environment="west", service="queue",
            deployment="green", valid_at=6, known_at=9,
            report_latest_common=report, **options)

    def test_pairwise_overlap_is_insufficient(self):
        rows = [self.a, self.b, replace(self.b, source="sync"), replace(self.c, source="sync"),
                replace(self.a, source="audit"), replace(self.c, source="audit"),
                replace(self.b, source="audit", collected_at=4),
                replace(self.c, collected_at=10)]
        result = self.read(*rows, report_latest_disjoint=True)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["slots"]["main"]["latest_disjoint"], [])
        self.assertEqual(result["slots"]["main"].pop("latest_common"), [])
        self.assertEqual(result, self.read(*rows, report=False, report_latest_disjoint=True))
        rows.append(replace(self.b, source="audit"))
        self.assertEqual(self.read(*rows)["slots"]["main"]["latest_common"], [self.b.resource])

    def test_sorted_ties_and_single_source_in_another_slot(self):
        rows = [self.b, self.a, self.a, self.c, replace(self.c, slot="backup"),
                replace(self.b, source="sync", collected_at=8),
                replace(self.a, source="sync", collected_at=8)]
        for order in (rows, reversed(rows)):
            slots = self.read(*order)["slots"]
            self.assertEqual(slots["main"]["latest_common"], [self.a.resource, self.b.resource])
            self.assertEqual(slots["backup"]["latest_common"], [self.c.resource])

    def test_restricted_and_incomplete(self):
        hidden = replace(self.b, source="other")
        result = self.read(self.a, hidden, asset_grants={("lab", "west", self.a.resource)})
        self.assertEqual((result["status"], result["reason"]), ("partial", "restricted"))
        self.assertEqual(result["slots"], self.read(self.a)["slots"])
        self.assertEqual(self.read(hidden, asset_grants=set())["slots"], {})
        partial = self.read(self.a, replace(self.b, source=None))
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["slots"]["main"]["latest_common"], [self.a.resource])

    def test_empty_and_invalid(self):
        self.assertEqual(self.read()["status"], "unknown")
        with self.assertRaises(ValueError):
            self.read(report=1)
