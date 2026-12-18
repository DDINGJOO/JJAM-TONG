from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, CatalogSnapshot, query_catalog_coverage


class CatalogCoverageTest(unittest.TestCase):
    def setUp(self):
        self.key = ("zone/a", "queue", "4")
        self.other = ("zone/b", "queue", "4")
        self.link = AssetClaim("org", "dev", "reader", "d", self.key, "ops",
                               "observed", "discovery", 1, 6, 3)
        self.snapshot = CatalogSnapshot("org", "dev", 5, 6, (self.key, self.other),
                                        (self.key,), ("reader", "writer"))

    def query(self, *rows, snapshot=None, **kwargs):
        options = dict(organization="org", environment="dev", valid_at=5,
                       known_at=6, coverage="complete")
        options.update(kwargs)
        return query_catalog_coverage(rows, snapshot or self.snapshot, **options)

    def test_independent_inventories_and_time(self):
        result = self.query(self.link, replace(self.link, service="writer", collected_at=7),
                            replace(self.link, service="writer", environment="qa"))
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["unregistered"], [self.other])
        self.assertEqual(result["unmapped"], ["writer"])
        self.assertEqual(self.query()["unregistered"], [self.other])
        self.assertEqual(self.query(self.link, replace(self.link, service="writer"))["unmapped"], [])

    def test_stale_evidence_survives_expiry_without_current_decision(self):
        for coverage in ("outage", "missing_tags", "failed", "complete", "unknown"):
            result = self.query(self.link, coverage=coverage, valid_at=9)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["evidence_at"], 5)
            self.assertEqual(result["historical_links"]["reader"][0]["claims"], (self.link,))
            self.assertFalse({"unmapped", "unregistered", "links"} & result.keys())

    def test_denied_and_wrong_scope(self):
        for option in (dict(coverage="denied"), dict(environment="qa"), dict(organization="x")):
            self.assertEqual(self.query(self.link, **option), {"status": "restricted"})

    def test_invalid_or_unavailable_is_not_empty(self):
        missing = query_catalog_coverage([], None, organization="org", environment="dev",
                                         valid_at=5, known_at=6, coverage="complete")
        self.assertEqual(missing["status"], "unknown")
        for option in (dict(known_at=5), dict(valid_at=4)):
            self.assertEqual(self.query(self.link, **option)["status"], "unknown")
        self.assertEqual(self.query(snapshot=replace(self.snapshot, registered=None))["status"],
                         "partial")
        self.assertNotIn("unmapped", self.query(replace(self.link, source="")))
        with self.assertRaises(ValueError):
            self.query(valid_at=True)
        empty = replace(self.snapshot, services=(), discovered=(), registered=())
        self.assertEqual(self.query(snapshot=empty),
                         dict(status="complete", links={}, unmapped=[], unregistered=[]))
