from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import (
    AssetRetraction, RevisedAssetClaim, query_asset_retractions,
)


class AssetRetractionTest(unittest.TestCase):
    def setUp(self):
        resource = ("campus", "queue", "east")
        self.link = RevisedAssetClaim("coop", "live", "orders", "blue", resource,
                                      "dispatch", "declared", "registry", 1, 9, 5, "c2", "r7")
        self.notice = AssetRetraction("coop", "live", "orders", "blue", resource,
                                      "registry", "c2", "r7", 12)
        self.args = dict(organization="coop", environment="live", service="orders",
                         deployment="blue", resource=resource, valid_at=4, known_at=12,
                         asset_grants={("coop", "live", resource)},
                         expected_sources={"registry", "audit"},
                         source_grants={("coop", "live", "registry"), ("coop", "live", "audit")})

    def query(self, claims, notices, **kwargs):
        return query_asset_retractions(claims, notices, **dict(self.args, **kwargs))

    def test_replay_before_and_after_first_notice(self):
        notices = [replace(self.notice, collected_at=15), self.notice]
        before = self.query([self.link], notices, known_at=11)
        self.assertEqual(before["status"], "candidate")
        self.assertEqual(before["withdrawn"], [])
        self.assertEqual(before["active"][0]["collectedAt"], 5)
        for tick in (12, 16):
            after = self.query([self.link], notices, known_at=tick)
            self.assertEqual((after["status"], after["active"]), ("unknown", []))
            self.assertEqual(after["withdrawn"], [
                dict(claim=before["active"][0], retraction=dict(source="registry", collectedAt=12))])
        self.assertEqual(self.query([self.link], notices, valid_at=9)["withdrawn"], [])
        self.assertEqual(self.query([self.link], notices, known_at=11), before)

    def test_no_cross_scope_or_revision_withdrawal(self):
        for change in (dict(organization="neighbor"), dict(environment="stage"),
                       dict(service="inventory"), dict(deployment="green"),
                       dict(resource=("campus", "queue", "west")), dict(source="audit"),
                       dict(catalog_revision="c3"), dict(mapping_revision="r8")):
            with self.subTest(change=change):
                replay = self.query([self.link], [replace(self.notice, **change)])
                self.assertEqual(replay["status"], "candidate")
                self.assertEqual(replay["withdrawn"], [])

    def test_conflict_preserves_other_publisher_and_new_revision(self):
        other = replace(self.link, source="audit", owner="ops")
        claims = [self.link, other]
        self.assertEqual(self.query(claims, [])["status"], "conflict")
        replay = self.query(claims, [self.notice])
        self.assertEqual([row["source"] for row in replay["active"]], ["audit"])
        self.assertEqual(replay["status"], "candidate")
        revised = replace(self.link, mapping_revision="r8", collected_at=10)
        replay = self.query([self.link, revised], [self.notice])
        self.assertEqual([row["mappingRevision"] for row in replay["active"]], ["r8"])

    def test_revocation_withholds_history_and_live_evidence(self):
        for grants in (dict(asset_grants=set()), dict(source_grants={("coop", "live", "audit")})):
            self.assertEqual(self.query([self.link], [self.notice], **grants), {"status": "restricted"})

    def test_missing_feeds_and_incomplete_history(self):
        self.assertEqual(self.query(None, None)["missing"], ["claims", "retractions"])
        self.assertEqual(self.query([self.link], None)["status"], "unknown")
        self.assertEqual(self.query([], [])["status"], "unknown")
        self.assertEqual(self.query([replace(self.link, kind="observed")], [self.notice])["withdrawn"], [])
        for bad in (replace(self.notice, mapping_revision=""), replace(self.notice, collected_at=False)):
            self.assertEqual(self.query([self.link], [bad])["status"], "partial")


if __name__ == "__main__":
    unittest.main()
