from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_asset_neighbors import peer_asset_neighbor_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_incident_peer_asset_neighbors, query_incident_peer_asset_overlap,
)


def peer_asset_overlap_sample(neighbors=None, assets=None, snapshot=None, workload=None):
    data, kw = peer_asset_neighbor_sample(assets, snapshot, workload)
    if neighbors is None:
        neighbors = query_incident_peer_asset_neighbors(data, **kw)
    return data, dict(kw, neighbors=neighbors, neighbor=neighbors["candidates"][0])


class PeerAssetOverlapTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = peer_asset_overlap_sample()
        self.ctx = self.kw["synthetic"]
        self.peer, self.other = self.ctx.claims[-2:]

    def query(self, **changes):
        return query_incident_peer_asset_overlap(self.data, **dict(self.kw, **changes))

    def test_intersection_by_source(self):
        peer = replace(self.peer, valid_from=9, valid_until=13)
        other = replace(self.other, valid_from=10, valid_until=16)
        second = replace(other, valid_from=6, valid_until=11, source="plan", kind="declared")
        claims = self.ctx.claims[:-2] + (peer, other, other, second, replace(other, deployment="blue-v2"))
        ctx = replace(self.ctx, claims=claims)
        inputs = {k: v for k, v in self.kw.items() if k not in ("neighbors", "neighbor")}
        page = query_incident_peer_asset_neighbors(self.data, **dict(inputs, synthetic=ctx))
        result = self.query(synthetic=ctx, neighbors=page)
        self.assertEqual(("complete", 2, "unknown", "unknown", self.kw["asset"]),
                         tuple(result[k] for k in ("status", "count", "usage", "propagation", "asset")))
        self.assertCountEqual(result["intervals"], [
            dict(sourceSha256=sha256(b"inventory").hexdigest(), kind="observed",
                 validFrom=10, validUntil=13),
            dict(sourceSha256=sha256(b"plan").hexdigest(), kind="declared",
                 validFrom=9, validUntil=11)])
        self.assertNotIn("consumer", str(result))

    def test_excluded_claims_cannot_extend_window(self):
        excluded = tuple(replace(self.other, **change) for change in (
            dict(valid_until=10), dict(valid_from=11, valid_until=16),
            dict(collected_at=13), dict(organization="elsewhere"), dict(environment="dev")))
        expected = self.query()
        self.assertEqual(1, expected["count"])
        self.assertEqual(expected, self.query(synthetic=replace(self.ctx, claims=self.ctx.claims + excluded)))
        for claim in excluded:
            ctx = replace(self.ctx, claims=self.ctx.claims[:-1] + (claim,))
            self.assertNotIn("intervals", self.query(synthetic=ctx))

    def test_replay_and_authority(self):
        for key, field in (("neighbors", "buildSha256"), ("neighbor", "sourceSha256"),
                           ("assets", "buildSha256"), ("asset", "assetSha256"),
                           ("request", "referenceSha256"), ("snapshot", "buildSha256")):
            altered = dict(self.kw[key], **{field: "b"*64})
            self.assertNotIn("intervals", self.query(**{key: altered}))
        for key in ("asset_grants", "execution_grants", "request_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**{key: set()}))
        for key in ("neighbor_coverage", "asset_coverage", "request_coverage"):
            result = self.query(**{key: "unknown"})
            self.assertEqual("partial", result["status"])
            self.assertNotIn("count", result)
        self.assertEqual("missing_scope", query_incident_peer_asset_overlap(self.data)["reason"])
