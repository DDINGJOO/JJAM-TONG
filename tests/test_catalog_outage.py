from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, CatalogSnapshot, query_catalog_coverage


class CatalogOutageTest(unittest.TestCase):
    key = ("site", "disk", "1")
    other = ("cloud", "disk", "1")
    snapshot = CatalogSnapshot("lab", "qa", 4, 5, (key, other), (key,), ("a", "b"))
    link = AssetClaim("lab", "qa", "a", "dep", key, "ops", "declared", "map", 1, 6, 5)

    def query(self, *claims, snapshot=snapshot, **options):
        args = dict(organization="lab", environment="qa", valid_at=9, known_at=10,
                    coverage="outage", historical_coverage="complete")
        return query_catalog_coverage(claims, snapshot, **{**args, **options})

    def test_frozen_before_correction_and_expiry(self):
        result = self.query(self.link, replace(self.link, service="b", collected_at=6),
                            replace(self.link, service="b", organization="elsewhere"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["evidence_at"], result["historical_known_at"]), (4, 5))
        self.assertEqual(result["historical_unregistered"], [self.other])
        self.assertEqual(result["historical_unmapped"], ["b"])
        self.assertEqual(list(result["historical_links"]), ["a"])
        self.assertFalse({"unregistered", "unmapped", "links"} & result.keys())

    def test_empty_and_uncertain(self):
        empty = self.query(snapshot=replace(self.snapshot, services=(), discovered=()))
        self.assertEqual(empty["historical_unmapped"], [])
        self.assertEqual(empty["historical_unregistered"], [])
        for result in (self.query(historical_coverage="unknown"), self.query(valid_at=4),
                       self.query(self.link, replace(self.link, owner="other")),
                       self.query(replace(self.link, source=""))):
            self.assertEqual(result["status"], "partial")
            self.assertNotIn("historical_unmapped", result)
            self.assertNotIn("historical_unregistered", result)

    def test_visibility(self):
        self.assertEqual(self.query(snapshot=None)["reason"], "snapshot_unavailable")
        self.assertEqual(self.query(known_at=4)["reason"], "not_yet_known")
        for options in (dict(organization="other"), dict(environment="live"), dict(coverage="denied")):
            self.assertEqual(self.query(**options), {"status": "restricted"})
        with self.assertRaises(ValueError):
            self.query(known_at=False)
