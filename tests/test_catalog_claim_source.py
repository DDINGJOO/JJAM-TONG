import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets


class ClaimSourceTest(unittest.TestCase):
    link = AssetClaim("lab", "stage", "books", "east", ("dc", "store", "17"),
                      "library", "observed", "scan", 1, 9, 4)

    def read(self, *claims, **options):
        return query_assets(iter(claims), organization="lab", environment="stage",
                            service="books", deployment="east", claim_kind="observed",
                            valid_at=5, known_at=6, **options)

    def test_source_must_match_the_same_link_and_keeps_peer_evidence(self):
        peers = (replace(self.link, source="audit"),
                 replace(self.link, deployment="west"),
                 replace(self.link, kind="declared"),
                 replace(self.link, service="loans", source="scan", owner="finance"))
        options = dict(shared_with="loans", claim_source="scan")
        self.assertEqual(self.read(*peers, **options), dict(status="unknown", assets=[]))
        claims = peers + (self.link,)
        self.assertEqual(self.read(*claims, **options), dict(status="conflict", assets=[
            dict(resource=self.link.resource, claims=claims, status="conflict", owner=None)]))
        self.assertEqual(self.read(*peers), self.read(*peers, claim_source="audit"))

    def test_missing_source_does_not_confirm_a_match(self):
        for source in (None, " ", 2):
            with self.assertRaises(ValueError):
                self.read(self.link, claim_source=source)
            missing = replace(self.link, source=source)
            self.assertEqual(self.read(missing, claim_source="scan"),
                             dict(status="partial", assets=[]))
            result = self.read(missing, self.link, claim_source="scan")
            self.assertEqual(result["status"], "partial")
            self.assertIsNone(result["assets"][0]["owner"])

    def test_authorization_and_time_precede_selection(self):
        grants = {("lab", "stage", self.link.resource)}
        options = dict(asset_grants=grants, claim_source="scan")
        self.assertEqual(self.read(self.link, **options)["status"], "complete")
        self.assertEqual(self.read(replace(self.link, collected_at=7),
                                   replace(self.link, valid_until=5), **options),
                         dict(status="unknown", assets=[]))
        grants.clear()
        self.assertEqual(self.read(self.link, **options),
                         dict(status="restricted", reason="restricted", assets=[]))
