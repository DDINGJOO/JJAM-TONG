from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_request_asset_incidents import incident_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_asset_validity, query_request_asset_incidents


class IncidentValidityTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = incident_sample()
        self.data["traces"][0]["endUnixNano"] = "11000000000"
        ctx = self.kw["synthetic"]
        self.claim = ctx.claims[0]
        self.kw["asset_grants"].add((self.claim.organization, self.claim.environment, ("east", "disk", "2")))
        self.link = ctx.links[0]
        first = ctx.events[0]
        second = dict(first, origin=dict(first["origin"], source="second", occurredAt=11))
        self.ctx = replace(ctx, links=(replace(self.link, valid_until=12),),
                           claims=(self.claim,), events=(second, first))

    def query(self, **changes):
        return query_incident_asset_validity(self.data, **dict(self.kw, synthetic=replace(self.ctx, **changes)))

    def test_expiry_between_occurrences(self):
        result = self.query()
        self.assertEqual("partial", result["status"])
        first, second = result["references"]
        self.assertEqual((10, 11), (first["occurredAt"], second["occurredAt"]))
        self.assertEqual("match", first["validity"]["status"])
        self.assertEqual("unknown", second["validity"]["status"])
        self.assertEqual(sha256(b"second").hexdigest(), second["sourceSha256"])
        self.assertEqual("temporal_only", result["match"])
        legacy = query_request_asset_incidents(self.data, **dict(self.kw, synthetic=self.ctx))
        self.assertEqual("complete", legacy["status"])
        self.assertEqual(legacy["references"], [
            {key: row[key] for key in ("sourceSha256", "referenceSha256")}
            for row in result["references"]])

    def test_only_selected_source_and_deployment_at_cutoff(self):
        renewal = replace(self.claim, valid_from=11, valid_until=14, collected_at=13)
        claims = (self.claim, renewal)
        self.assertEqual("partial", self.query(claims=claims)["status"])
        self.assertEqual("complete", self.query(claims=claims, known_at=13)["status"])
        for change in (dict(service="peer"), dict(deployment="green"), dict(organization="else"),
                       dict(environment="stage"), dict(source="other"), dict(kind="declared"),
                       dict(resource=("east", "disk", "2"))):
            with self.subTest(change=change):
                other = replace(renewal, **change)
                row = self.query(claims=(self.claim, other), known_at=13)["references"][1]
                self.assertNotEqual("match", row["validity"]["status"])

    def test_workload_reassigned(self):
        claims = (replace(self.claim, valid_until=14),)
        for change in (dict(build="e"*64), dict(deployment="green"), dict(service="peer")):
            later = replace(self.link, valid_from=11, valid_until=14,
                            execution=replace(self.link.execution, **change))
            result = self.query(claims=claims, links=(self.link, later))
            self.assertEqual("unverified_deployment", result["references"][1]["validity"]["reason"])

    def test_restrictions_and_missing(self):
        scope, grant = next(iter(self.kw["permissions"].items()))
        for change in (dict(asset_grants=set()), dict(permissions={}),
                       dict(permissions={scope: dict(grant, fields={"source", "reference"})})):
            result = query_incident_asset_validity(self.data, **dict(self.kw, **change))
            self.assertEqual(dict(origin="synthetic", status="restricted"), result)
        self.assertEqual("missing_scope", query_incident_asset_validity(self.data)["reason"])
        self.assertEqual("gap", self.query(event_coverage="unknown")["reason"])
        self.assertEqual(0, self.query(events=())["count"])
        self.assertNotIn("references", self.query(claims=()))
