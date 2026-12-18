from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_request_asset_incidents import incident_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_shared_impact


class SharedImpactTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = incident_sample()
        self.ctx = self.kw["synthetic"]
        self.direct, self.peer, self.other = self.ctx.claims

    def query(self, **changes):
        return query_incident_shared_impact(self.data, **dict(self.kw, **changes))

    def sharing(self, *claims, cutoff=12, coverage="complete"):
        ctx = replace(self.ctx, claims=(self.direct, *claims), known_at=cutoff)
        result = self.query(synthetic=ctx, peer_coverage=coverage)
        ref, = result["references"]
        self.assertEqual((sha256(b"audit").hexdigest(), sha256(b"r1").hexdigest(), 10),
                         (ref["sourceSha256"], ref["referenceSha256"], ref["occurredAt"]))
        self.assertEqual(self.kw["selection"], result["selection"])
        self.assertEqual("unknown", ref["sharing"]["propagation"])
        return ref["sharing"]

    def test_peer_claim_sources_do_not_prove_propagation(self):
        declared = replace(self.peer, deployment="preview", kind="declared", source="catalog")
        sharing = self.sharing(self.other, self.peer, declared, self.peer)
        self.assertEqual("complete", sharing["status"])
        self.assertCountEqual(sharing["candidates"], [
            dict(serviceSha256=sha256(b"peer").hexdigest(),
                 deploymentSha256=sha256(deployment).hexdigest(),
                 sourceSha256=sha256(source).hexdigest(), kind=kind)
            for deployment, source, kind in [(b"preview", b"catalog", "declared"),
                                              (b"blue", b"hidden", "observed")]])
        self.assertNotIn("hidden", str(sharing))

    def test_history_and_scope(self):
        late = replace(self.peer, collected_at=13)
        excluded = [replace(self.peer, **change) for change in (
            dict(organization="south"), dict(environment="stage"),
            dict(resource=("west", "disk", "2")), dict(valid_until=10),
            dict(valid_from=11, valid_until=12))]
        self.assertEqual([], self.sharing(late, *excluded)["candidates"])
        self.assertEqual(1, len(self.sharing(late, *excluded, cutoff=13)["candidates"]))

    def test_inventory_and_identity_gaps(self):
        self.assertEqual("partial", self.query()["status"])
        self.assertEqual("unknown_inventory", self.sharing(coverage="unknown")["reason"])
        self.assertNotIn("references", self.query(selection=dict(
            self.kw["selection"], buildSha256="a"*64)))
        wrong_event = dict(self.ctx.events[0], build="a"*64)
        self.assertEqual([], self.query(synthetic=replace(self.ctx, events=(wrong_event,)))["references"])
        self.assertEqual("missing_scope", query_incident_shared_impact(self.data)["reason"])

    def test_revocation(self):
        scope = self.ctx.events[0]["scope"]
        revoked = {scope: dict(self.kw["permissions"][scope], current=False)}
        for changes in (dict(asset_grants=set()), dict(permissions=revoked)):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**changes))
