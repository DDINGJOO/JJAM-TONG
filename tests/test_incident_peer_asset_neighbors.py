from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_request_assets import peer_request_asset_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_incident_peer_asset_neighbors, query_incident_peer_request_assets,
)


def peer_asset_neighbor_sample(assets=None, snapshot=None, workload=None):
    data, kw = peer_request_asset_sample(snapshot, workload)
    if assets is None:
        assets = query_incident_peer_request_assets(data, **kw)
    ctx = kw["synthetic"]
    neighbor = replace(ctx.claims[-1], service="consumer", deployment="green",
                       source="inventory", kind="observed")
    kw.update(assets=assets, asset=assets["references"][0], neighbor_coverage="complete",
              synthetic=replace(ctx, claims=ctx.claims + (neighbor,)))
    return data, kw


class PeerAssetNeighborsTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = peer_asset_neighbor_sample()
        self.ctx = self.kw["synthetic"]
        self.neighbor = self.ctx.claims[-1]

    def query(self, *claims, **changes):
        ctx = replace(self.ctx, claims=self.ctx.claims[:-1] + claims)
        kw = dict(self.kw, synthetic=ctx)
        return query_incident_peer_asset_neighbors(self.data, **dict(kw, **changes))

    def test_other_deployments_and_provenance(self):
        peer = self.ctx.claims[-2]
        sibling = replace(peer, deployment="canary")
        result = self.query(self.neighbor, sibling, self.neighbor)
        self.assertEqual(("complete", 2, "unknown", "unknown", self.kw["asset"], self.kw["request"]),
                         tuple(result[k] for k in ("status", "count", "usage", "propagation",
                                                   "asset", "request")))
        for claim in (self.neighbor, sibling):
            self.assertIn(dict(serviceSha256=sha256(claim.service.encode()).hexdigest(),
                               deploymentSha256=sha256(claim.deployment.encode()).hexdigest(),
                               sourceSha256=sha256(claim.source.encode()).hexdigest(),
                               kind=claim.kind), result["candidates"])
        self.assertNotIn("consumer", str(result))
        self.assertEqual("missing_scope", query_incident_peer_asset_neighbors(self.data)["reason"])

    def test_only_matching_asset_in_scope_at_cutoff(self):
        original = self.ctx.execution
        excluded = [replace(self.neighbor, **change) for change in (
            dict(resource=("west", "queue", "7")), dict(organization="other"),
            dict(environment="dev"), dict(collected_at=13), dict(valid_until=10),
            dict(valid_from=11, valid_until=15),
            dict(service=original.service, deployment=original.deployment))]
        result = self.query(*excluded)
        self.assertEqual(("complete", 0, []), (result["status"], result["count"], result["candidates"]))

    def test_missing_permissions_and_incomplete_inventory(self):
        for key in ("asset_grants", "execution_grants", "request_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"),
                             self.query(self.neighbor, **{key: set()}))
        for key in ("neighbor_coverage", "asset_coverage", "peer_coverage"):
            result = self.query(self.neighbor, **{key: "unknown"})
            self.assertNotIn("count", result)
            self.assertNotIn("candidates", result)

    def test_replay(self):
        for key, field in (("asset", "sourceSha256"), ("assets", "buildSha256"),
                           ("snapshot", "buildSha256"), ("request", "referenceSha256")):
            altered = dict(self.kw[key], **{field: "f"*64})
            self.assertNotIn("candidates", self.query(self.neighbor, **{key: altered}))
