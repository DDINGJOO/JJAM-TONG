from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_request_asset_incidents import incident_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_asset_owners, query_incident_asset_validity


class IncidentOwnersTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = incident_sample()
        self.ctx = self.kw["synthetic"]
        self.claim = self.ctx.claims[0]
        self.event = self.ctx.events[0]

    def query(self, **changes):
        return query_incident_asset_owners(self.data, **dict(self.kw, **changes))

    def test_only_direct_claims_at_occurrence(self):
        other = replace(self.claim, valid_from=11, valid_until=20, owner="current")
        claims = self.ctx.claims + (other, self.claim) + tuple(
            replace(self.claim, owner="other", **change)
            for change in (dict(organization="elsewhere"), dict(environment="elsewhere")))
        result = self.query(synthetic=replace(self.ctx, claims=claims))
        ref, = result["references"]
        self.assertEqual(("partial", "complete", 12, 10),
                         (result["collectionStatus"], result["status"], result["knownAt"], ref["occurredAt"]))
        self.assertEqual(dict(status="reported", claims=[dict(kind="observed",
                              ownerSha256=sha256(b"team").hexdigest(),
                              sourceSha256=sha256(b"inventory").hexdigest())]), ref["ownership"])
        self.assertNotIn("never-export", str(result))

    def test_change_and_late_arrival(self):
        self.data["traces"][0]["endUnixNano"] = "11000000000"
        event = dict(self.event, origin=dict(self.event["origin"], occurredAt=11))
        later = replace(self.claim, valid_from=11, valid_until=13, owner="replacement", collected_at=13)
        ctx = replace(self.ctx, events=(event,), links=(replace(self.ctx.links[0], valid_until=12),),
                      claims=(self.claim, later))
        early = self.query(synthetic=ctx)["references"][0]
        self.assertEqual("unknown", early["ownership"]["status"])
        late = self.query(synthetic=replace(ctx, known_at=13))["references"][0]
        self.assertEqual(sha256(b"replacement").hexdigest(), late["ownership"]["claims"][0]["ownerSha256"])
        for change in (dict(service="peer"), dict(deployment="other"), dict(source="other")):
            changed = replace(ctx, known_at=13, claims=(self.claim, replace(later, **change)))
            self.assertNotIn("claims", self.query(synthetic=changed)["references"][0]["ownership"])

    def test_disputes_preserve_direct_sources_only(self):
        other = replace(self.claim, owner="disputed", source="alternate")
        for field, count in (({}, 2), (dict(service="peer"), 1), (dict(deployment="green"), 1)):
            ctx = replace(self.ctx, claims=(self.claim, replace(other, **field)))
            result = self.query(synthetic=ctx)
            owners = result["references"][0]["ownership"]
            self.assertEqual(("partial", "conflict", count), (result["status"], owners["status"], len(owners["claims"])))
            if field:
                self.assertNotIn(sha256(b"disputed").hexdigest(), str(result))
            self.assertEqual("conflict", query_incident_asset_validity(
                self.data, **dict(self.kw, synthetic=ctx))["status"])

    def test_no_unauthorized_or_unverified_details(self):
        scope = self.event["scope"]
        revoked = {scope: dict(self.kw["permissions"][scope], current=False)}
        for kwargs in (dict(asset_grants=set()), dict(permissions=revoked)):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**kwargs))
        for kwargs in (dict(selection=dict(self.kw["selection"], buildSha256="a"*64)),
                       dict(synthetic=replace(self.ctx, claims=(replace(self.claim, owner=""),))),
                       dict(synthetic=None)):
            result = self.query(**kwargs)
            self.assertNotIn("references", result)
            self.assertNotEqual("complete", result["status"])
