"""Synthetic, pre-authorized deployment proposals for BDD-CAT-003."""

from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import (
    AssetClaim, MappingProposal, query_assets, query_mapping_candidates,
)


class MappingCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.scope = dict(organization="lab", environment="west", service="mix",
                          valid_at=5, known_at=6)
        self.one = MappingProposal("lab", "west", "mix", "v2", "primary",
                                   ("account-a", "db", "same"), "tags", 1, 9, 6)

    def read(self, *rows):
        return query_mapping_candidates(rows, deployment="v2", **self.scope)

    def test_exclusive_slot_and_independent_resources(self):
        peer = replace(self.one, source="inventory")
        other = replace(peer, resource=("site-b", "db", "same"))
        result = self.read(self.one, peer, replace(other, slot="backup"))
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(set(result["slots"]), {"primary", "backup"})
        result = self.read(self.one, peer, other)
        self.assertEqual(result["status"], "conflict")
        first, second = result["slots"]["primary"]["candidates"]
        self.assertEqual(first["proposals"], (self.one, peer))
        self.assertEqual(second["proposals"], (other,))

    def test_incomplete_identity_and_scope(self):
        for change in (dict(resource=("", "db", "same")), dict(source=" "),
                       dict(slot=""), dict(collected_at=None)):
            result = self.read(self.one, replace(self.one, **change))
            self.assertEqual(result["status"], "partial")
            self.assertTrue(result["incomplete"])
        hidden = [replace(self.one, **change) for change in (
            dict(organization="else"), dict(environment="east"), dict(service="clip"),
            dict(deployment="v1"), dict(valid_until=5), dict(collected_at=7))]
        self.assertEqual(self.read(*hidden), self.read())
        self.assertEqual(self.read()["status"], "unknown")
        with self.assertRaises(ValueError):
            query_mapping_candidates([], deployment="", **self.scope)

    def test_proposals_never_contribute_to_ownership(self):
        link = AssetClaim("lab", "west", "mix", "v2", self.one.resource, "media",
                          "declared", "catalog", 1, 9, 4)
        self.assertEqual(query_assets([self.one], **self.scope)["assets"], [])
        self.assertEqual(query_assets([self.one, link], **self.scope),
                         query_assets([link], **self.scope))
