from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_events import peer_event_sample
from jjamtong.tools.evidence_web.flow_join import query_incident_peer_requests
from jjamtong.tools.evidence_web.workload_evidence import Request


def peer_request_sample(workload=None):
    data, args = peer_event_sample(workload)
    peer = args["synthetic"].links[-1].execution
    request = Request("private-id", 10, peer.resource, "peer-proxy", 11)
    incident = dict(sourceSha256=sha256(b"peer-log").hexdigest(),
                    referenceSha256=sha256(b"p2").hexdigest(), occurredAt=10)
    return data, dict(args, incident=incident, request_grants={peer},
                      requests=((peer, request),), request_coverage="complete")


class PeerRequestsTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = peer_request_sample()
        self.peer, self.request = self.kw["requests"][0]

    def query(self, **changes):
        return query_incident_peer_requests(self.data, **dict(self.kw, **changes))

    def test_pinned_workload_and_source(self):
        result = self.query()
        self.assertEqual(("complete", 1, "unknown", "temporal_only", 12, self.peer.build),
                         tuple(result[k] for k in ("status", "count", "propagation", "match",
                                                   "knownAt", "buildSha256")))
        self.assertEqual(result["references"], [dict(
            referenceSha256=sha256(b"private-id").hexdigest(),
            sourceSha256=sha256(b"peer-proxy").hexdigest(),
            workloadSha256=sha256(b'["eks","zone","uid"]').hexdigest(),
            occurredAt=10, collectedAt=11)])
        self.assertNotIn("private-id", str(result))
        self.assertEqual("missing_scope", query_incident_peer_requests(self.data)["reason"])

    def test_other_scopes_and_ticks(self):
        others = [replace(self.peer, **change) for change in (
            dict(organization="elsewhere"), dict(environment="dev"), dict(build="f"*64),
            dict(service="old"), dict(deployment="green"), dict(resource=("eks", "zone", "new")))]
        observations = [(run, replace(self.request, resource=run.resource)) for run in others]
        observations.append((self.peer, replace(self.request, occurred_at=11)))
        empty = self.query(requests=observations)
        self.assertEqual(("complete", 0, []), (empty["status"], empty["count"], empty["references"]))
        self.assertEqual(empty, self.query(requests=()))

    def test_unknown_is_not_zero(self):
        for changes in (dict(requests=None), dict(request_coverage="unknown"),
                        dict(requests=((self.peer, replace(self.request, collected_at=13)),)),
                        dict(requests=((self.peer, replace(self.request, resource=())),))):
            result = self.query(**changes)
            self.assertEqual("partial", result["status"])
            self.assertNotIn("count", result)

    def test_current_permissions_and_replay(self):
        for key in ("request_grants", "execution_grants", "asset_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**{key: set()}))
        self.assertNotIn("references", self.query(incident=dict(self.kw["incident"], occurredAt=11)))
        self.assertNotIn("references", self.query(workload=dict(self.kw["workload"], knownAt=13)))
        self.assertNotIn("references", self.query(peer_coverage="unknown"))
