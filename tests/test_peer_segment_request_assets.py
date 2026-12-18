from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_segment_requests import segment_sample
from jjamtong.tools.evidence_web.flow_join import query_peer_segment_request_assets, query_peer_segment_requests


def segment_asset_sample(evidence=None, before=False):
    args = () if evidence is None else tuple(
        evidence[key]["synthetic"] for key in ("matrix", "neighbors", "teams", "builds", "history"))
    data, kw = segment_sample(*args, index=0 if before else 1)
    if evidence is None:
        page = query_peer_segment_requests(data, **kw)
    else:
        kw["assets"] = evidence["assets"]["synthetic"]
        kw["asset"] = evidence["matrix"]["synthetic"]["asset"]
        page = evidence["segmentRequests"]["before" if before else "synthetic"]
    ref = page["references"][0]
    run = next(g for g in kw["segment_grants"] if g.build == ref["buildSha256"])
    shared = replace(kw["synthetic"].claims[-1], valid_from=7, valid_until=9, collected_at=12)
    other = replace(shared, valid_from=9, valid_until=11, resource=("west", "cache", "blue"),
                    source="replacement")
    kw["asset_grants"].add((run.organization, run.environment, other.resource))
    return data, dict(kw, requests_page=page, selected_request=ref, catalog_coverage="complete",
                      catalog_links=((run, shared), (run, other)))


def segment_asset_results(evidence):
    data, kw = segment_asset_sample(evidence)
    previous, old = segment_asset_sample(evidence, before=True)
    (run, shared), (_, other) = kw["catalog_links"]
    def query(**changes):
        return query_peer_segment_request_assets(data, **dict(kw, **changes))
    return dict(actual=query_peer_segment_request_assets(data),
                before=query_peer_segment_request_assets(previous, **old), synthetic=query(),
                retained=query(catalog_links=((run, replace(shared, valid_until=11)),)),
                conflict=query(catalog_links=((run, other), (run, replace(other, owner="another-team",
                                                                          source="secondary")))),
                empty=query(catalog_links=()), gap=query(catalog_coverage="unknown"),
                access=query(segment_grants=set()))


class SegmentAssetTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = segment_asset_sample()
        (self.run, self.shared), (_, self.other) = self.kw["catalog_links"]

    def query(self, **changes):
        return query_peer_segment_request_assets(self.data, **dict(self.kw, **changes))

    def test_asset_replacement(self):
        results = segment_asset_results(None)
        before, after = results["before"], results["synthetic"]
        self.assertEqual(before["sharedAssetSha256"], after["sharedAssetSha256"])
        self.assertEqual(before["request"]["referenceSha256"], after["request"]["referenceSha256"])
        self.assertNotEqual(before["request"]["buildSha256"], after["request"]["buildSha256"])
        self.assertTrue(before["sharedLinked"])
        self.assertFalse(after["sharedLinked"])
        self.assertTrue(results["retained"]["sharedLinked"])
        for item, claim in ((before, self.shared), (after, self.other)):
            self.assertEqual(("complete", 1, "unknown", "unknown"),
                             tuple(item[k] for k in ("status", "count", "usage", "propagation")))
            link = item["references"][0]
            self.assertEqual((claim.valid_from, claim.valid_until, 12, sha256(claim.source.encode()).hexdigest()),
                             tuple(link[k] for k in ("validFrom", "validUntil", "collectedAt", "sourceSha256")))
        self.assertEqual(("conflict", 2), (results["conflict"]["status"], results["conflict"]["count"]))
        self.assertEqual("partial", results["gap"]["status"])
        self.assertEqual("missing_scope", results["actual"]["reason"])

    def test_unrelated_or_late(self):
        for change in (dict(resource=("cloud", "west", "old")), dict(build="c"*64),
                       dict(organization="elsewhere"), dict(environment="elsewhere"),
                       dict(service="elsewhere"), dict(deployment="elsewhere")):
            result = self.query(catalog_links=((replace(self.run, **change), self.other),))
            self.assertEqual(("empty", []), (result["status"], result["references"]))
        for late in (replace(self.other, collected_at=13), replace(self.other, valid_from=10)):
            self.assertEqual("empty", self.query(catalog_links=((self.run, late),))["status"])
        wrong = replace(self.other, organization="different")
        self.assertEqual("partial", self.query(catalog_links=((self.run, wrong),))["status"])

    def test_reauthorize(self):
        other = (self.run.organization, self.run.environment, self.other.resource)
        for change in (dict(asset_grants=self.kw["asset_grants"] - {other}), dict(segment_grants=set())):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**change))
        for change in (dict(selected_request=dict(self.kw["selected_request"], occurredAt=9.0)),
                       dict(requests_page=dict(self.kw["requests_page"], knownAt=13))):
            self.assertEqual(dict(origin="synthetic", status="unknown", reason="unverified_segment_request"),
                             self.query(**change))
