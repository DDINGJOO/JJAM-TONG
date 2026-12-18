from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_requests import peer_request_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_peer_request_assets, query_incident_peer_requests


def peer_request_asset_sample(snapshot=None, workload=None):
    data, context = peer_request_sample(workload)
    if snapshot is None:
        snapshot = query_incident_peer_requests(data, **context)
    ctx = context["synthetic"]
    extra = replace(ctx.claims[1], resource=("east", "queue", "7"), source="manifest",
                    kind="declared", collected_at=12)
    context.update(synthetic=replace(ctx, claims=ctx.claims + (extra,)),
                   snapshot=snapshot, request=snapshot["references"][0], asset_coverage="complete")
    context["asset_grants"].add((extra.organization, extra.environment, extra.resource))
    return data, context


class PeerRequestAssetsTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = peer_request_asset_sample()
        self.ctx = self.kw["synthetic"]
        self.extra = self.ctx.claims[-1]

    def query(self, **changes):
        return query_incident_peer_request_assets(self.data, **dict(self.kw, **changes))

    def test_deployment_links_exclude_shared_and_other_services(self):
        observed = replace(self.extra, source="monitor", kind="observed")
        other = replace(self.extra, source="another", service="third")
        result = self.query(synthetic=replace(self.ctx, claims=self.ctx.claims + (other, observed)))
        self.assertEqual(("complete", 2, "unknown", self.kw["request"]),
                         tuple(result[k] for k in ("status", "count", "usage", "request")))
        self.assertEqual(result["references"], sorted([
            dict(assetSha256=sha256(b'["east","queue","7"]').hexdigest(),
                 sourceSha256=sha256(source).hexdigest(), kind=kind)
            for source, kind in ((b"manifest", "declared"), (b"monitor", "observed"))],
            key=lambda ref: ref["sourceSha256"]))
        self.assertNotIn("private-id", str(result))
        self.assertEqual("missing_scope", query_incident_peer_request_assets(self.data)["reason"])

    def test_inventory_at_cutoff(self):
        excluded = tuple(replace(self.extra, **change) for change in (
            dict(organization="south"), dict(environment="dev"), dict(deployment="green"),
            dict(collected_at=13), dict(valid_from=11, valid_until=15), dict(valid_until=10)))
        empty = self.query(synthetic=replace(self.ctx, claims=self.ctx.claims[:-1] + excluded))
        self.assertEqual(("complete", 0, []), (empty["status"], empty["count"], empty["references"]))
        for key in ("request_coverage", "asset_coverage", "peer_coverage"):
            result = self.query(**{key: "unknown"})
            self.assertEqual("partial", result["status"])
            self.assertNotIn("count", result)

    def test_replay_scope_and_reference(self):
        peer, request = self.kw["requests"][0]
        for changes in (dict(snapshot=dict(self.kw["snapshot"], buildSha256="f"*64)),
                        dict(request=dict(self.kw["request"], sourceSha256="a"*64)),
                        dict(requests=((replace(peer, build="f"*64), request),)),
                        dict(incident=dict(self.kw["incident"], occurredAt=11))):
            self.assertNotIn("references", self.query(**changes))

    def test_revoked_permissions(self):
        shared_only = {g for g in self.kw["asset_grants"] if g[2] != self.extra.resource}
        for changes in (dict(asset_grants=shared_only), dict(request_grants=set()),
                        dict(execution_grants=set()), dict(permissions={})):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**changes))
