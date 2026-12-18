from dataclasses import replace
import unittest

from tests.test_cut_successor_teams import digest, team_inputs
from jjamtong.tools.evidence_web.flow_join import (
    DeploymentTeamClaim, query_cut_successor_handoff, query_cut_successor_teams,
)


def handoff_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_successor_owners": evidence["componentDependencyCutSuccessorOwners"]})
    data, kw = team_inputs(previous)
    page = (query_cut_successor_teams(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_successor_teams"]["converging"])
    run = kw["retired_use"].link.execution
    team = DeploymentTeamClaim(run.organization, run.environment, run.service, run.deployment, run.build,
                               "initial-team", "prior-register", 12, 14, 15)
    return data, dict(kw, successor_teams_page=page, retired_team_coverage="complete",
                      retired_team_grants={run}, retired_teams=[(run, team)])


def successor_handoff_sample(evidence=None):
    data, kw = handoff_inputs(evidence)
    (run, team), = kw["retired_teams"]

    def query(**patch):
        return query_cut_successor_handoff(data, **dict(kw, **patch))

    def rows(**patch):
        return [(run, replace(team, **patch))]

    expired = rows(team="earlier", valid_from=10, valid_until=12)
    return dict(actual=query_cut_successor_handoff(data), converging=query(retired_teams=expired + rows()),
                same=query(retired_teams=rows(team="response-team")), expired=query(retired_teams=expired),
                empty=query(retired_teams=[]), gap=query(retired_team_coverage="partial"),
                late=query(retired_teams=rows(collected_at=16)), conflict=query(retired_teams=rows() + rows(team="other")),
                restricted=query(retired_team_grants=set()), successorRestricted=query(successor_team_grants=set()),
                mismatch=query(successor_teams_page={}), other=query(retired_teams=rows(request_build="other")))


class SuccessorHandoffTest(unittest.TestCase):
    def test_two_failure_assignments(self):
        results = successor_handoff_sample()
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("changed", "unknown", "unknown"),
                         (page["teamComparison"], page["actualHandoff"], page["causation"]))
        self.assertEqual((12, 14, 14, 14, 15),
                         (page["selectedFailure"]["occurredAt"], page["retired"]["validUntil"],
                          page["successor"]["validFrom"], page["firstRequest"]["occurredAt"], page["knownAt"]))
        self.assertEqual([dict(teamSha256=digest("initial-team"), sourceSha256=digest("prior-register"),
                               validFrom=12, validUntil=14, collectedAt=15)], page["retiredTeams"])
        self.assertEqual(digest("service-register"), page["successorTeams"][0]["sourceSha256"])
        self.assertEqual(digest("response-team"), page["successorTeams"][0]["teamSha256"])
        self.assertEqual("same", results["same"]["teamComparison"])
        for key, status in (("expired", "partial"), ("empty", "partial"), ("gap", "partial"),
                            ("conflict", "conflict"), ("restricted", "restricted"), ("other", "partial"),
                            ("successorRestricted", "restricted"), ("mismatch", "unknown"), ("late", "partial")):
            self.assertEqual(status, results[key]["status"])
            self.assertFalse(results[key].keys() - {"origin", "status", "reason"})
        self.assertEqual("late_contact", results["late"]["reason"])

    def test_scope_and_replay(self):
        data, kw = handoff_inputs()
        (run, team), = kw["retired_teams"]

        def query(**patch):
            return query_cut_successor_handoff(data, **dict(kw, **patch))

        for key in ("organization", "environment", "service", "deployment", "request_build"):
            result = query(retired_teams=[(run, replace(team, **{key: "elsewhere"}))])
            self.assertEqual("contact_scope_mismatch", result["reason"])
        self.assertEqual("restricted", query(retired_team_grants=kw["successor_team_grants"])["status"])
        page = kw["successor_page"]
        altered = dict(page, selectedFailure=dict(page["selectedFailure"], occurredAt=13))
        self.assertEqual("unverified_successor", query(successor_page=altered)["reason"])
        changed = dict(kw["successor_teams_page"], serviceTeams=[])
        self.assertEqual("unverified_successor_teams", query(successor_teams_page=changed)["reason"])
        self.assertEqual("partial", query(retired_teams=[(run, replace(team, valid_from=13))])["status"])
