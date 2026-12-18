from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_join_asset_references import sample
from jjamtong.tools.evidence_web.flow_join import query_join_asset_references, query_request_asset_incidents
from jjamtong.tools.evidence_web.security_events import Scope


def incident_sample():
    data, ctx, grants = sample()
    data["traces"][0]["startUnixNano"] = "10000000000"
    run = ctx.execution
    scope = Scope(run.organization, run.environment, run.service)
    event = dict(scope=scope, resource=ctx.claims[0].resource, deployment=run.deployment,
                 build=run.build, origin=dict(source="audit", reference="r1", occurredAt=10,
                                              knownAt=12), payload="never-export")
    ctx = replace(ctx, trace=dict(ctx.trace, target_at="10000000000"),
                  analysis=dict(ctx.analysis, target_at="10000000000"),
                  events=(event,), event_coverage="complete")
    joined = query_join_asset_references(data, synthetic=ctx, asset_grants=grants)
    selection = dict(joined["references"][0], traceSha256=joined["traceSha256"],
                     buildSha256=joined["buildSha256"], deploymentSha256=joined["deploymentSha256"])
    permissions = {scope: dict(original=True, current=True, mapped=True,
                               references={("audit", "r1"), ("second", "r1")})}
    return data, dict(synthetic=ctx, asset_grants=grants, selection=selection, permissions=permissions)


class IncidentTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = incident_sample()
        self.ctx = self.kw["synthetic"]
        self.event = self.ctx.events[0]

    def query(self, **changes):
        return query_request_asset_incidents(self.data, **dict(self.kw, **changes))

    def test_sources_and_replica(self):
        other = dict(self.event, origin=dict(self.event["origin"], source="second"))
        result = self.query(synthetic=replace(self.ctx, events=(other, self.event, other)))
        refs = [dict(sourceSha256=sha256(s).hexdigest(), referenceSha256=sha256(b"r1").hexdigest())
                for s in (b"audit", b"second")]
        self.assertEqual(result, dict(origin="synthetic", collectionStatus="partial",
                                     status="complete", selection=self.kw["selection"],
                                     match="temporal_only", count=2, references=refs))

    def test_other_contexts_do_not_match(self):
        scope = self.event["scope"]
        changes = [dict(scope=scope._replace(organization="other")),
                   dict(scope=scope._replace(environment="stage")),
                   dict(scope=scope._replace(service="peer")),
                   dict(build="f"*64), dict(deployment="green"),
                   dict(resource=("west", "disk", "2"))]
        for change in (dict(occurredAt=9), dict(occurredAt=11), dict(knownAt=13)):
            changes.append(dict(origin=dict(self.event["origin"], **change)))
        events = tuple(dict(self.event, **change) for change in changes)
        result = self.query(synthetic=replace(self.ctx, events=events))
        self.assertEqual(("complete", 0), (result["status"], result["count"]))

    def test_stale_selection_and_missing_evidence(self):
        self.assertEqual(query_request_asset_incidents(self.data),
                         dict(origin="recorded", status="unknown", reason="missing_scope"))
        for key in self.kw["selection"]:
            stale = dict(self.kw["selection"], **{key: "e"*64})
            self.assertEqual(self.query(selection=stale)["reason"], "unverified_reference")
        for change in (dict(resource=None), dict(scope=None), dict(deployment=""), dict(build=None),
                       dict(origin=dict(self.event["origin"], reference=""))):
            result = self.query(synthetic=replace(self.ctx, events=(dict(self.event, **change),)))
            self.assertEqual("partial", result["status"])
            self.assertNotIn("count", result)
        self.assertEqual(self.query(synthetic=replace(self.ctx, events=(), event_coverage="unknown")),
                         dict(origin="synthetic", status="partial", reason="gap"))

    def test_grants(self):
        scope = self.event["scope"]
        grant = self.kw["permissions"][scope]
        for change in (dict(asset_grants=set()), dict(permissions={}),
                       dict(permissions={scope: dict(grant, current=False)}),
                       dict(permissions={scope: dict(grant, fields={"source"})}),
                       dict(permissions={scope: dict(grant, references={("second", "r1")})})):
            self.assertEqual(self.query(**change), dict(origin="synthetic", status="restricted"))
