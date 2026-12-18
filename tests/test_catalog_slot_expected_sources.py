from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates


class SlotExpectedSources(unittest.TestCase):
    main = MappingProposal("org", "west", "reader", "green", "main",
                           ("dc", "disk", "1"), "inventory", 1, 20, 4)
    spare = replace(main, slot="spare", source="mirror", resource=("dc", "disk", "2"))

    def read(self, *rows, **options):
        return query_mapping_candidates(rows, organization="org", environment="west",
                                        service="reader", deployment="green",
                                        valid_at=5, known_at=8, **options)

    def test_independent_and_common_requirements(self):
        rows = (self.main, self.spare, replace(self.main, slot="cache"))
        rules = {"main": {"inventory"}, "spare": frozenset({"mirror"})}
        result = self.read(*rows, slot_expected_sources=rules)
        for slot in rules:
            self.assertEqual(result["slots"][slot].pop("missing_sources"), [])
        self.assertEqual(result, self.read(*rows))
        result = self.read(*rows, expected_sources={"audit", "inventory"},
                           slot_expected_sources=rules, proposal_sources={"mirror"})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["slots"]["spare"]["missing_sources"], ["audit", "inventory"])
        self.assertEqual(set(result["slots"]), {"spare"})

    def test_conflict_and_visibility(self):
        rules = {"main": {"mirror", "audit"}, "spare": {"inventory"}}
        extra = replace(self.spare, slot="main")
        result = self.read(self.main, extra, slot_expected_sources=rules)
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["slots"]["main"]["missing_sources"], ["audit"])
        result = self.read(self.main, extra, self.spare, slot_expected_sources=rules,
                           asset_grants={("org", "west", self.main.resource)})
        self.assertEqual(result["reason"], "restricted")
        self.assertEqual(set(result["slots"]), {"main"})
        self.assertEqual(result["slots"]["main"]["missing_sources"], ["audit", "mirror"])
        self.assertEqual(self.read(slot_expected_sources=rules), self.read())

    def test_invalid_rules(self):
        for rules in (None, {}, [], {" ": {"a"}}, {1: {"a"}}, {"main": set()},
                      {"main": ["a"]}, {"main": {" "}}, {"main": {1}}):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                self.read(slot_expected_sources=rules)
