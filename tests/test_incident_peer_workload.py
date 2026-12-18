from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_request_asset_incidents import incident_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_peer_workload, query_incident_shared_impact


def peer_sample():
    data, kw = incident_sample()
    ref, = query_incident_shared_impact(data, **kw)["references"]
    candidate, = ref["sharing"]["candidates"]
    ctx = kw["synthetic"]
    peer = replace(ctx.execution, service="peer", build="e"*64, resource=("eks", "zone", "uid"))
    link = replace(ctx.links[0], execution=peer, source="peer-watch")
    kw.update(incident={k: ref[k] for k in ("sourceSha256", "referenceSha256", "occurredAt")},
              candidate=candidate, execution_grants={peer},
              synthetic=replace(ctx, links=ctx.links + (link,)))
    return data, kw


class PeerWorkloadTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = peer_sample()
        self.ctx = self.kw["synthetic"]
        self.direct, self.link = self.ctx.links

    def query(self, *links, **changes):
        if links:
            changes.update(synthetic=replace(self.ctx, links=(self.direct, *links)),
                           execution_grants={link.execution for link in links})
        return query_incident_peer_workload(self.data, **dict(self.kw, **changes))

    def test_selected_observation(self):
        result = self.query()
        self.assertEqual(("match", "unknown", 12, "partial"),
                         tuple(result[k] for k in ("status", "propagation", "knownAt", "sharingStatus")))
        self.assertEqual([dict(buildSha256="e"*64, kind="observed", collectedAt=12,
                               workloadSha256=sha256(b'["eks","zone","uid"]').hexdigest(),
                               sourceSha256=sha256(b"peer-watch").hexdigest())], result["evidence"])
        self.assertEqual("missing_scope", query_incident_peer_workload(self.data)["reason"])

    def test_declaration_and_conflict(self):
        declared = replace(self.link, kind="declared")
        self.assertEqual("declaration_only", self.query(declared)["reason"])
        second = replace(self.link, execution=replace(self.link.execution, build="f"*64))
        self.assertEqual("conflict", self.query(self.link, second)["status"])
        self.assertEqual("match", self.query(declared, self.link)["status"])

    def test_temporal_and_scope_boundaries(self):
        for change in (dict(valid_until=10), dict(valid_from=11, valid_until=14), dict(collected_at=13)):
            self.assertEqual("no_link", self.query(replace(self.link, **change))["reason"])
        for change in (dict(organization="west"), dict(environment="prod"), dict(deployment="green")):
            foreign = replace(self.link, execution=replace(self.link.execution, **change))
            self.assertEqual("restricted", self.query(foreign)["status"])
            self.assertEqual(self.query(), self.query(foreign, self.link))

    def test_tamper_and_revocation(self):
        for name in ("candidate", "incident", "selection"):
            for key in self.kw[name]:
                changed = dict(self.kw[name], **{key: "a"*64})
                self.assertNotIn("evidence", self.query(**{name: changed}))
        scope = self.ctx.events[0]["scope"]
        revoked = {scope: dict(self.kw["permissions"][scope], current=False)}
        for changes in (dict(asset_grants=set()), dict(execution_grants=set()), dict(permissions=revoked)):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**changes))
