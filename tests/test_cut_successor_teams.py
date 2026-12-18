from dataclasses import replace
import unittest

from tests.test_cut_successor_owners import digest, owner_inputs
from jjamtong.tools.evidence_web.flow_join import (
    DeploymentTeamClaim, query_cut_successor_owners, query_cut_successor_teams,
)


def team_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_consumer_successor": evidence["componentDependencyCutConsumerSuccessor"]})
    data, kw = owner_inputs(previous)
    page = (query_cut_successor_owners(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_successor_owners"]["converging"])
    run = kw["successor_uses"][0].link.execution
    team = DeploymentTeamClaim(run.organization, run.environment, run.service, run.deployment, run.build,
                               "response-team", "service-register", 14, 18, 15)
    return data, dict(kw, successor_owners_page=page, successor_team_coverage="complete",
                      successor_team_grants={run}, successor_teams=[(run, team)])


def successor_teams_sample(evidence=None):
    data, kw = team_inputs(evidence)
    (run, team), = kw["successor_teams"]

    def query(**patch):
        return query_cut_successor_teams(data, **dict(kw, **patch))

    def rows(**patch):
        return [(run, replace(team, **patch))]

    old = rows(team="previous", valid_from=10, valid_until=14)
    return dict(actual=query_cut_successor_teams(data), converging=query(successor_teams=old + rows()),
                same=query(successor_teams=rows(team="current-team")), expired=query(successor_teams=old),
                empty=query(successor_teams=[]), gap=query(successor_team_coverage="partial"),
                late=query(successor_teams=rows(collected_at=16)),
                conflict=query(successor_teams=rows() + rows(team="overlap")),
                restricted=query(successor_team_grants=set()), assetRestricted=query(successor_owner_grants=set()),
                mismatch=query(successor_owners_page={}), other=query(successor_teams=rows(environment="other")))


class SuccessorTeamsTest(unittest.TestCase):
    def test_contacts_at_handoff(self):
        results = successor_teams_sample()
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("reported", "different", "unknown"),
                         (page["serviceTeam"], page["identifierComparison"], page["actualOwnership"]))
        self.assertEqual("same", results["same"]["identifierComparison"])
        self.assertEqual(digest("current-team"), page["assetOwners"][0]["ownerSha256"])
        self.assertEqual(digest("new-14"), page["firstRequest"]["referenceSha256"])
        self.assertEqual([dict(teamSha256=digest("response-team"), sourceSha256=digest("service-register"),
                               validFrom=14, validUntil=18, collectedAt=15)], page["serviceTeams"])
        for key, status in (("expired", "partial"), ("empty", "partial"), ("gap", "partial"),
                            ("conflict", "conflict"), ("restricted", "restricted"), ("other", "partial"),
                            ("assetRestricted", "restricted"), ("mismatch", "unknown"), ("late", "partial")):
            self.assertEqual(status, results[key]["status"])
            self.assertFalse({"assetOwners", "serviceTeams", "identifierComparison"} & results[key].keys())
        self.assertEqual("late_contact", results["late"]["reason"])

    def test_scope_and_replay(self):
        data, kw = team_inputs()
        (run, team), = kw["successor_teams"]

        def query(**patch):
            return query_cut_successor_teams(data, **dict(kw, **patch))

        for field in ("organization", "environment", "service", "deployment", "request_build"):
            claim = replace(team, **{field: "other"})
            self.assertEqual("contact_scope_mismatch", query(successor_teams=[(run, claim)])["reason"])
        self.assertEqual("restricted", query(successor_team_grants={replace(run, build="other")})["status"])
        page = kw["successor_owners_page"]
        for patch in (dict(firstRequest=dict(page["firstRequest"], occurredAt=15)),
                      dict(successor=dict(page["successor"], generationSha256=digest("old"))),
                      dict(assetOwners=[])):
            self.assertEqual("unverified_successor_owners",
                             query(successor_owners_page=dict(page, **patch))["reason"])
        self.assertEqual(1, len(query(successor_teams=[(run, team)] * 2)["serviceTeams"]))
        self.assertEqual("partial", query(successor_teams=[(run, replace(team, valid_from=15))])["status"])
