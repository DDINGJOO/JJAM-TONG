from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_segment_request_assets import segment_asset_sample
from tests.test_peer_segment_request_teams import assignment_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_peer_segment_asset_contacts, query_peer_segment_request_assets,
    query_peer_segment_request_teams,
)


def contact_sample(evidence=None, before=False):
    data, kw = segment_asset_sample(evidence, before)
    _, assignments = assignment_sample(before=before)
    roster = {key: val for key, val in assignments.items() if key.startswith("assignment_")}
    if evidence is None:
        assets = query_peer_segment_request_assets(data, **kw)
        common = {k: v for k, v in kw.items() if not k.startswith("catalog_")}
        teams = query_peer_segment_request_teams(data, **common, **roster)
    else:
        phase = "before" if before else "synthetic"
        assets = evidence["parallel"]["pm_core_peer_segment_request_assets"][phase]
        teams = evidence["requestTeams"][phase]
    ref = assets["references"][0]
    run, claim = kw["catalog_links"][0 if before else 1]
    primary = replace(claim, source="register", owner="first" if before else "operations")
    return data, dict(kw, **roster, assets_page=assets, teams_page=teams, selected_asset=ref,
                      owner_grants={(run, ref["assetSha256"])}, owner_coverage="complete",
                      owner_claims=((run, primary), (run, replace(primary, source="inventory"))))


def contact_results(evidence):
    data, kw = contact_sample(evidence)
    previous, old = contact_sample(evidence, True)
    run, claim = kw["owner_claims"][0]

    def query(**changes):
        return query_peer_segment_asset_contacts(data, **dict(kw, **changes))

    return dict(actual=query_peer_segment_asset_contacts(data),
                before=query_peer_segment_asset_contacts(previous, **old), synthetic=query(),
                conflict=query(owner_claims=((run, claim), (run, replace(claim, owner="second",
                                                                         source="inventory")))),
                missing=query(owner_claims=()), gap=query(owner_coverage="unknown"),
                late=query(owner_claims=((run, replace(claim, collected_at=13)),)),
                access=query(owner_grants=set()))


class ContactTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = contact_sample()
        self.run, self.claim = self.kw["owner_claims"][0]

    def query(self, **changes):
        return query_peer_segment_asset_contacts(self.data, **dict(self.kw, **changes))

    def test_contact_change(self):
        rows = contact_results(None)
        self.assertEqual("missing_scope", rows["actual"]["reason"])
        before, after = rows["before"], rows["synthetic"]
        self.assertNotEqual(before["request"]["buildSha256"], after["request"]["buildSha256"])
        self.assertNotEqual(before["selectedAsset"]["assetSha256"], after["selectedAsset"]["assetSha256"])
        self.assertEqual([], before["confirmWith"])
        self.assertEqual([sha256(b"second").hexdigest()], after["confirmWith"])
        self.assertEqual(("reported", "unknown", "unknown", "unknown"),
                         tuple(after[k] for k in ("status", "usage", "actualOwnership", "propagation")))
        self.assertEqual({sha256(s).hexdigest() for s in (b"register", b"inventory")},
                         {c["sourceSha256"] for c in after["ownerClaims"]})
        for claim in after["ownerClaims"]:
            self.assertEqual((sha256(b"operations").hexdigest(), 9, 11, 12),
                             tuple(claim[k] for k in ("ownerSha256", "validFrom", "validUntil", "collectedAt")))
        self.assertEqual(("conflict", "reported", after["confirmWith"]),
                         tuple(rows["conflict"][k] for k in ("status", "deploymentStatus", "confirmWith")))
        for key in ("missing", "late"):
            self.assertEqual("missing_owner_at_cutoff", rows[key]["reason"])
            self.assertEqual([], rows[key]["ownerClaims"])
        self.assertEqual("partial", rows["gap"]["status"])

    def test_other_scope(self):
        for change in (dict(resource=("cloud", "east", "old")), dict(build="f"*64),
                       dict(organization="other"), dict(environment="other"), dict(deployment="other")):
            result = self.query(owner_claims=((replace(self.run, **change), self.claim),))
            self.assertEqual("missing_owner_at_cutoff", result["reason"])
        for change in (dict(valid_until=9, valid_from=7), dict(valid_from=10),
                       dict(resource=("cloud", "other", "generation")), dict(service="elsewhere")):
            result = self.query(owner_claims=((self.run, replace(self.claim, **change)),))
            self.assertEqual("missing_owner_at_cutoff", result["reason"])

    def test_replay(self):
        for grant in ("assignment_grants", "owner_grants", "segment_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**{grant: set()}))
        for key, override in (("selected_asset", dict(validFrom=9.0)),
                              ("teams_page", dict(knownAt=14)),
                              ("assets_page", dict(count=2))):
            result = self.query(**{key: dict(self.kw[key], **override)})
            self.assertEqual(dict(origin="synthetic", status="unknown", reason="unverified_asset_contact"),
                             result)
