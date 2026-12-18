from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_events import peer_event_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_peer_owners


class PeerOwnersTest(unittest.TestCase):
    def setUp(self):
        self.data, self.args = peer_event_sample()
        self.ctx = self.args["synthetic"]
        self.origin, self.peer, self.other = self.ctx.claims
        self.event = dict(sourceSha256=sha256(b"peer-log").hexdigest(),
                          referenceSha256=sha256(b"p2").hexdigest(), occurredAt=10)
        self.args["incident"] = self.event

    def query(self, **changes):
        return query_incident_peer_owners(self.data, **dict(self.args, **changes))

    def test_only_peer_deployment(self):
        result = self.query()
        self.assertEqual("reported", result["status"])
        self.assertEqual([dict(ownerSha256=sha256(b"team").hexdigest(),
                               sourceSha256=sha256(b"hidden").hexdigest(), kind="observed")],
                         result["claims"])
        self.assertEqual((self.event, 12, "e"*64, "unknown"),
                         tuple(result[k] for k in ("incident", "knownAt", "buildSha256", "propagation")))
        self.assertEqual("missing_scope", query_incident_peer_owners(self.data)["reason"])
        self.assertNotIn("never-export", str(result))

    def test_claim_window_and_conflict(self):
        later = replace(self.peer, owner="new", source="transfer")
        for change in (dict(valid_until=10), dict(valid_from=11, valid_until=15),
                       dict(collected_at=13), dict(organization="east"), dict(environment="stage")):
            ctx = replace(self.ctx, claims=(replace(later, **change), *self.ctx.claims))
            self.assertEqual(self.query(), self.query(synthetic=ctx))
        ctx = replace(self.ctx, claims=(*self.ctx.claims, later))
        conflict = self.query(synthetic=ctx)
        self.assertEqual("conflict", conflict["status"])
        self.assertNotIn("claims", conflict)
        changed = tuple(replace(c, owner="new") for c in self.ctx.claims)
        result = self.query(synthetic=replace(self.ctx, claims=changed))
        self.assertEqual(sha256(b"new").hexdigest(), result["claims"][0]["ownerSha256"])
        for claims in ((self.origin, self.other), (self.origin, replace(self.peer, owner=""))):
            self.assertNotIn("claims", self.query(synthetic=replace(self.ctx, claims=claims)))

    def test_selected_event_and_build(self):
        original, event = self.ctx.events
        for events in ((original,), (original, dict(event, build="f"*64)),
                       (original, dict(event, deployment="retired"))):
            self.assertEqual("unverified_peer_event",
                             self.query(synthetic=replace(self.ctx, events=events))["reason"])
        for change in (dict(occurredAt=10.0), dict(referenceSha256="a"*64), dict(sourceSha256="a"*64)):
            self.assertNotIn("claims", self.query(incident=dict(self.event, **change)))
        self.assertNotIn("claims", self.query(workload=dict(self.args["workload"], knownAt=11)))
        self.assertNotIn("claims", self.query(peer_coverage="unknown"))

    def test_grants_rechecked(self):
        denied = dict(origin="synthetic", status="restricted")
        for scope, grant in self.args["permissions"].items():
            permissions = dict(self.args["permissions"])
            permissions[scope] = dict(grant, current=False)
            self.assertEqual(denied, self.query(permissions=permissions))
        self.assertEqual(denied, self.query(asset_grants=set()))
        self.assertEqual(denied, self.query(execution_grants=set()))
