from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_segment_requests import segment_sample
from jjamtong.tools.evidence_web.flow_join import (
    DeploymentTeamClaim, query_peer_segment_request_teams, query_peer_segment_requests,
)


def assignment_sample(evidence=None, before=False):
    args = () if evidence is None else tuple(
        evidence[key]["synthetic"] for key in ("matrix", "neighbors", "teams", "builds", "history"))
    data, kw = segment_sample(*args, index=0 if before else 1)
    page = (query_peer_segment_requests(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_peer_segment_requests"]["before" if before else "synthetic"])
    ref = page["references"][0]
    run = next(g for g in kw["segment_grants"] if g.build == ref["buildSha256"])
    scope = (run.organization, run.environment, run.service, run.deployment, run.build)
    claims = (DeploymentTeamClaim(*scope, "first", "schedule", 6, 9, 12),
              DeploymentTeamClaim(*scope, "second", "handover", 9, 12, 12))
    return data, dict(kw, requests_page=page, selected_request=ref, assignment_claims=claims,
                      assignment_grants={scope}, assignment_coverage="complete")


def assignment_results(evidence):
    data, kw = assignment_sample(evidence)
    previous, old = assignment_sample(evidence, before=True)
    current = kw["assignment_claims"][1]
    def query(**changes):
        return query_peer_segment_request_teams(data, **dict(kw, **changes))
    return dict(actual=query_peer_segment_request_teams(data),
                before=query_peer_segment_request_teams(previous, **old), synthetic=query(),
                conflict=query(assignment_claims=(current, replace(current, team="third"))),
                missing=query(assignment_claims=()), gap=query(assignment_coverage="unknown"),
                access=query(assignment_grants=set()))


class AssignmentTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = assignment_sample()
        self.claim = self.kw["assignment_claims"][1]

    def query(self, **changes):
        return query_peer_segment_request_teams(self.data, **dict(self.kw, **changes))

    def test_handover(self):
        data, old = assignment_sample(before=True)
        before = query_peer_segment_request_teams(data, **old)
        after = self.query()
        self.assertEqual(before["request"]["referenceSha256"], after["request"]["referenceSha256"])
        self.assertNotEqual(before["request"]["buildSha256"], after["request"]["buildSha256"])
        for row, name, source, start in ((before, b"first", b"schedule", 6),
                                         (after, b"second", b"handover", 9)):
            self.assertEqual(("reported", "unknown", "unknown"),
                             (row["status"], row["usage"], row["propagation"]))
            self.assertEqual([dict(teamSha256=sha256(name).hexdigest(),
                                   sourceSha256=sha256(source).hexdigest(),
                                   validFrom=start, validUntil=start+3, collectedAt=12)],
                             row["deploymentTeams"])
        conflict = self.query(assignment_claims=(self.claim, replace(self.claim, team="third")))
        self.assertEqual(("conflict", 2), (conflict["status"], len(conflict["deploymentTeams"])))
        self.assertEqual("partial", self.query(assignment_coverage="unknown")["status"])
        self.assertEqual("missing_scope", query_peer_segment_request_teams(data)["reason"])

    def test_scope(self):
        for change in (dict(organization="different"), dict(environment="different"),
                       dict(service="different"), dict(deployment="different"),
                       dict(request_build="f"*64), dict(collected_at=13), dict(valid_from=10)):
            result = self.query(assignment_claims=(replace(self.claim, **change),))
            self.assertEqual("missing_team_at_cutoff", result["reason"])
            self.assertNotIn("deploymentTeams", result)
        run, req = self.kw["segment_requests"][2]
        other = replace(run, resource=("kubernetes", "east", "prior-generation"))
        result = self.query(segment_requests=((other, replace(req, resource=other.resource)),),
                            execution_grants=self.kw["execution_grants"] | {other},
                            segment_grants={run, other})
        self.assertEqual("unverified_segment_request", result["reason"])

    def test_replay(self):
        for key in ("assignment_grants", "team_grants", "segment_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**{key: set()}))
        for change in (dict(selected_request=dict(self.kw["selected_request"], occurredAt=9.0)),
                       dict(selected_request=dict(self.kw["selected_request"], buildSha256="b"*64)),
                       dict(requests_page=dict(self.kw["requests_page"], knownAt=13))):
            self.assertEqual(dict(origin="synthetic", status="unknown", reason="unverified_segment_request"),
                             self.query(**change))
