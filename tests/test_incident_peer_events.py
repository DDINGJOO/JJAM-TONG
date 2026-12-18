from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_workload import peer_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_peer_events, query_incident_peer_workload


def peer_event_sample(workload=None):
    data, args = peer_sample()
    if workload is None:
        workload = query_incident_peer_workload(data, **args)
    ctx = args["synthetic"]
    original, = ctx.events
    peer = ctx.links[-1].execution
    scope = original["scope"]._replace(service=peer.service)
    event = dict(original, scope=scope, build=peer.build, deployment=peer.deployment,
                 origin=dict(original["origin"], source="peer-log", reference="p2"))
    grants = dict(args["permissions"])
    grants[scope] = dict(original=True, mapped=True, current=True,
                         references={("peer-log", "p2"), ("audit", "r1")})
    return data, dict(workload=workload, synthetic=replace(ctx, events=(original, event)),
                      permissions=grants, asset_grants=args["asset_grants"],
                      execution_grants=args["execution_grants"], peer_coverage="complete")


class PeerEventsTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = peer_event_sample()
        self.ctx = self.kw["synthetic"]
        self.original, self.event = self.ctx.events

    def query(self, **changes):
        return query_incident_peer_events(self.data, **dict(self.kw, **changes))

    def test_replay(self):
        result = self.query()
        self.assertEqual(result["workload"], self.kw["workload"])
        self.assertEqual(("complete", "temporal_only", "unknown", 1),
                         tuple(result[k] for k in ("status", "match", "propagation", "count")))
        self.assertEqual(result["references"], [dict(sourceSha256=sha256(b"peer-log").hexdigest(),
                         referenceSha256=sha256(b"p2").hexdigest(), occurredAt=10)])
        self.assertNotIn("never-export", str(result))
        self.assertEqual("missing_scope", query_incident_peer_events(self.data)["reason"])

    def test_visible_empty_and_gap(self):
        scope = self.event["scope"]
        others = [dict(scope=scope._replace(organization="elsewhere")),
                  dict(scope=scope._replace(environment="other")),
                  dict(deployment="past"), dict(build="f"*64), dict(resource=("x", "y", "z")),
                  dict(origin=self.original["origin"])]
        for times in (dict(occurredAt=9), dict(occurredAt=11), dict(knownAt=13)):
            others.append(dict(origin=dict(self.event["origin"], **times)))
        events = (self.original,) + tuple(dict(self.event, **change) for change in others)
        context = replace(self.ctx, events=events)
        result = self.query(synthetic=context)
        self.assertEqual(("complete", 0), (result["status"], result["count"]))
        gap = self.query(synthetic=context, peer_coverage="unknown")
        self.assertEqual(dict(origin="synthetic", status="partial", reason="gap"), gap)

    def test_current_rights(self):
        for scope, grant in self.kw["permissions"].items():
            for delta in (dict(current=False), dict(fields={"source", "reference"}), dict(references=set())):
                permissions = dict(self.kw["permissions"])
                permissions[scope] = dict(grant, **delta)
                self.assertEqual(dict(origin="synthetic", status="restricted"),
                                 self.query(permissions=permissions))
        for kw in (dict(execution_grants=set()), dict(asset_grants=set())):
            self.assertEqual("restricted", self.query(**kw)["status"])

    def test_unverified_evidence(self):
        direct, peer = self.ctx.links
        context = replace(self.ctx, links=(direct, replace(peer, kind="declared")))
        self.assertEqual("declaration_only", self.query(synthetic=context)["reason"])
        pins = self.kw["workload"]
        for key in ("workloadSha256", "buildSha256", "sourceSha256"):
            changed = dict(pins["evidence"][0], **{key: "0"*64})
            self.assertEqual("stale_workload", self.query(workload=dict(pins, evidence=[changed]))["reason"])
        self.assertEqual("stale_workload", self.query(workload=dict(pins, knownAt=11))["reason"])
