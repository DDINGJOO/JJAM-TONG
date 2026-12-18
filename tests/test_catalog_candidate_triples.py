"""Select different collection rounds for slots reported by one source."""
from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class CandidateTriplesTest(unittest.TestCase):
    a = MappingProposal("org", "dev", "search", "blue", "index",
                        ("zone", "disk", "1"), "sync", 1, 20, 5)
    b = replace(a, slot="cache", resource=("zone", "disk", "2"), collected_at=8)
    keys = frozenset({("index", "sync", 5), ("cache", "sync", 8)})

    def read(self, *rows, proposal_triples=keys, **options):
        return query_mapping_candidates(
            rows, organization="org", environment="dev", service="search",
            deployment="blue", valid_at=4, known_at=8, summarize_sources=True,
            report_source_conflicts=True, proposal_triples=proposal_triples, **options)

    def test_crossed_rounds_do_not_affect_conflicts_or_summary(self):
        crossed = (replace(self.a, slot="cache"), replace(self.b, slot="index"),
                   replace(self.a, collected_at=8), replace(self.a, source="other"))
        result = self.read(self.a, self.b, *crossed)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(set(result["slots"]), {"index", "cache"})
        self.assertEqual(result, self.read(self.a, self.b))
        self.assertEqual(result["slots"]["index"]["candidates"][0]["latest_by_source"],
                         {"sync": 5})
        self.assertEqual(self.read(*crossed)["status"], "unknown")
        rival = replace(self.a, resource=self.b.resource)
        conflict = self.read(self.a, rival)
        self.assertEqual(conflict["status"], "conflict")
        self.assertEqual(conflict["slots"]["index"]["conflicting_sources"], ["sync"])

    def test_intersection(self):
        self.assertEqual(self.read(self.a, self.b, collected_since=5), self.read(self.b))
        self.assertEqual(self.read(self.a, self.b, proposal_source_until={"sync": 5}),
                         self.read(self.a))
        self.assertEqual(self.read(self.a, self.b, proposal_pairs={("cache", "sync")}),
                         self.read(self.b))

    def test_unknown_provenance_and_access(self):
        for row in (replace(self.a, source=None), replace(self.a, slot=" "),
                    replace(self.a, collected_at=True)):
            self.assertEqual(self.read(row), dict(status="partial", slots={}, incomplete=True))
        grants = {("org", "dev", self.a.resource)}
        for hidden in (self.b, replace(self.b, collected_at=5)):
            self.assertEqual(self.read(self.a, hidden, asset_grants=grants),
                             dict(self.read(self.a), status="partial", reason="restricted"))
            self.assertEqual(self.read(hidden, asset_grants=grants)["status"], "restricted")

    def test_bad_keys(self):
        for keys in (None, set(), list(self.keys), {"abc"}, {("a", "b")},
                     {(" ", "b", 1)}, {("a", None, 2)}, {("a", "b", True)},
                     {("a", "b", 5.0)}):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                self.read(proposal_triples=keys)


if __name__ == "__main__":
    unittest.main()
