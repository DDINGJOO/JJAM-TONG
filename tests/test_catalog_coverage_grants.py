from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, CatalogSnapshot, query_catalog_coverage


class CoverageGrantsTest(unittest.TestCase):
    def setUp(self):
        self.a = ("east", "queue", "42")
        self.b = ("west", "queue", "42")
        self.link = AssetClaim("lab", "qa", "sink", "dep", self.a, "team",
                               "observed", "feed", 1, 9, 3)
        self.snapshot = CatalogSnapshot("lab", "qa", 4, 5, (self.a, self.b),
                                        (self.a,), ("sink", "idle"))
        self.one = {("lab", "qa", self.a)}
        self.all = self.one | {("lab", "qa", self.b)}

    def read(self, *others, past=False, snapshot=None, **options):
        return query_catalog_coverage(
            [self.link, *others], snapshot or self.snapshot, organization="lab",
            environment="qa", valid_at=8 if past else 4, known_at=9,
            coverage="outage" if past else "complete", historical_coverage="complete",
            **options)

    def test_full_access_preserves_negative_evidence_and_replay_cutoff(self):
        late = replace(self.link, resource=self.b, service="idle", collected_at=6)
        for past in (False, True):
            result = self.read(late, past=past, asset_grants=frozenset(self.all))
            self.assertEqual(result, self.read(late, past=past))
            prefix = "historical_" if past else ""
            self.assertEqual(result[prefix + "unregistered"], [self.b])
            self.assertEqual(result[prefix + "unmapped"], ["idle"] if past else [])

    def test_inventory_or_link_restriction_suppresses_negative_conclusions(self):
        for past in (False, True):
            key = "historical_links" if past else "links"
            for snapshot, rows in (
                (self.snapshot, ()),
                (replace(self.snapshot, discovered=(self.a,), registered=(self.a, self.b)), ()),
                (replace(self.snapshot, discovered=(self.a,)),
                 (replace(self.link, service="idle", resource=self.b),)),
            ):
                result = self.read(*rows, snapshot=snapshot, past=past, asset_grants=self.one)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["reason"], "restricted")
                self.assertEqual(result[key]["sink"][0]["claims"], (self.link,))
                self.assertNotIn("west", repr(result))
                self.assertFalse({"unmapped", "unregistered", "historical_unmapped",
                                  "historical_unregistered"} & result.keys())

    def test_uncertain_hidden_interval_is_not_proof_of_absence(self):
        snapshot = replace(self.snapshot, discovered=(self.a,))
        hidden = replace(self.link, resource=self.b, service="idle")
        for past in (False, True):
            key = "historical_unmapped" if past else "unmapped"
            for end in (None, 1, False, 4):
                result = self.read(replace(hidden, valid_until=end), snapshot=snapshot,
                                   past=past, asset_grants=self.one)
                if end == 4:
                    self.assertEqual(result[key], ["idle"])
                else:
                    self.assertEqual(result["reason"], "restricted")
                    self.assertNotIn(key, result)
                    self.assertNotIn("west", repr(result))

    def test_revoked_or_invalid_grants_withhold_identifiers(self):
        for past in (False, True):
            for grants in (None, [], set(), {("lab", "dev", self.a)}):
                self.assertEqual(self.read(past=past, asset_grants=grants),
                                 {"status": "restricted"})
