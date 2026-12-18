from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_request_asset_incidents import incident_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_knowledge_delta


class KnowledgeDeltaTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = incident_sample()
        self.ctx = replace(self.kw["synthetic"], known_at=13)
        self.event = self.ctx.events[0]
        self.scope = self.event["scope"]
        self.grant = self.kw["permissions"][self.scope]

    def query(self, previous=12, **changes):
        options = dict(self.kw, synthetic=self.ctx)
        options.update(changes)
        return query_incident_knowledge_delta(self.data, previous_known_at=previous, **options)

    def test_same_reference_distinct_sources_and_late_arrival(self):
        other = dict(self.event, origin=dict(self.event["origin"], source="second", knownAt=13))
        result = self.query(synthetic=replace(self.ctx, events=(other, self.event, other)))
        self.assertEqual(("complete", "partial", "temporal_only", 12, 13, 2),
                         tuple(result[k] for k in ("status", "collectionStatus", "match",
                                                  "previousKnownAt", "knownAt", "count")))
        old, new = result["references"]
        self.assertEqual(old["referenceSha256"], new["referenceSha256"])
        self.assertEqual(sha256(b"second").hexdigest(), new["sourceSha256"])
        self.assertEqual("unchanged", old["change"])
        self.assertEqual(old["validity"], old["previousValidity"])
        self.assertEqual("newly_known", new["change"])
        self.assertIsNone(new["previousValidity"])
        self.assertEqual(10, new["occurredAt"])
        self.assertNotIn("never-export", str(result))

    def test_later_inventory_restores_link_at_occurrence(self):
        self.data["traces"][0]["endUnixNano"] = "11000000000"
        event = dict(self.event, origin=dict(self.event["origin"], occurredAt=11))
        claim = self.ctx.claims[0]
        renewal = replace(claim, valid_from=11, valid_until=14, collected_at=13)
        ctx = replace(self.ctx, links=(replace(self.ctx.links[0], valid_until=12),),
                      claims=(claim, renewal), events=(event,))
        result = self.query(synthetic=ctx)
        self.assertEqual("partial", result["status"])
        row, = result["references"]
        self.assertEqual(("changed", 11, "match"),
                         (row["change"], row["occurredAt"], row["validity"]["status"]))
        self.assertNotEqual("match", row["previousValidity"]["status"])
        for other in (dict(service="peer"), dict(deployment="green"), dict(organization="other"),
                      dict(environment="stage"), dict(source="alternate")):
            unrelated = replace(ctx, claims=(claim, replace(renewal, **other)))
            ref, = self.query(synthetic=unrelated)["references"]
            self.assertNotEqual("match", ref["validity"]["status"])

    def test_scope_and_version(self):
        for change in (dict(scope=self.scope._replace(organization="other")),
                       dict(scope=self.scope._replace(environment="stage")),
                       dict(scope=self.scope._replace(service="peer")),
                       dict(build="f"*64), dict(deployment="green")):
            ctx = replace(self.ctx, events=(dict(self.event, **change),))
            self.assertEqual([], self.query(synthetic=ctx)["references"])
        stale = dict(self.kw["selection"], buildSha256="f"*64)
        self.assertNotIn("references", self.query(selection=stale))

    def test_incomparable_histories_hide_details(self):
        for grant in (dict(self.grant, current=False),
                      dict(self.grant, fields={"source", "reference", "occurredAt"})):
            self.assertEqual(dict(origin="synthetic", status="restricted"),
                             self.query(permissions={self.scope: grant}))
        self.assertEqual("restricted", self.query(asset_grants=set())["status"])
        self.assertEqual("missing_scope", self.query(synthetic=None)["reason"])
        conflict = dict(self.event, origin=dict(self.event["origin"], knownAt=13))
        for result in (self.query(11), self.query(13), self.query(True),
                       self.query(synthetic=replace(self.ctx, event_coverage="unknown")),
                       self.query(synthetic=replace(self.ctx, events=(self.event, conflict)))):
            self.assertNotEqual("complete", result["status"])
            self.assertNotIn("references", result)
            self.assertNotIn("selection", result)
