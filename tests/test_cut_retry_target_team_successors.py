from dataclasses import replace
import json
import unittest

from tests.test_cut_retry_component_target_teams import digest, team_inputs
from jjamtong.tools.evidence_web.flow_join import (
    RetryTeamTransfer, query_cut_retry_component_target_teams, query_cut_retry_target_team_successors,
)


def successor_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_retry_component_target_owners": evidence["componentDependencyCutRetryComponentTargetOwners"]})
    data, kw = team_inputs(previous)
    page = (query_cut_retry_component_target_teams(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_retry_component_target_teams"]["converging"])
    a, b = kw["component_accesses"]
    grants = {(item.call.parent.execution, item.asset, item.generation, role)
              for item in (a, b) for role in ("deployment", "asset")}
    rows = [RetryTeamTransfer(a, "deployment", "east", "blue", "handover", 16, 22, 17),
            RetryTeamTransfer(b, "asset", "west", "green", "catalog", 17, 25, 19),
            RetryTeamTransfer(b, "deployment", "north", "green", "schedule", 20, 26, 20)]
    return data, dict(kw, component_teams_page=page, investigation_at=20, transfers=rows,
                      transfer_grants=grants, transfer_coverage="complete")


def sample(evidence=None):
    data, kw = successor_inputs(evidence)
    a, b, c = kw["transfers"]

    def query(**patch):
        return query_cut_retry_target_team_successors(data, **dict(kw, **patch))

    return dict(actual=query_cut_retry_target_team_successors(data), converging=query(),
                gap=query(transfer_coverage="partial"), restricted=query(transfer_grants=set()),
                mismatch=query(component_teams_page={}), late=query(transfers=[a, b, replace(c, known_at=21)]),
                conflict=query(transfers=[a, b, c, replace(c, successor="orange")]))


class RetrySuccessorTest(unittest.TestCase):
    def test_handover(self):
        results = sample()
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("complete", 20), (page["status"], page["investigationAt"]))
        first, = page["prior"]["successors"]
        second, = page["following"]["successors"]
        self.assertEqual({"status": "unregistered"}, first["asset"])
        self.assertEqual(digest("x"), first["accessReferenceSha256"])
        self.assertEqual(digest("y"), second["accessReferenceSha256"])
        for row, before, after, source, start, end, known in (
                (first["deployment"], "east", "blue", "handover", 16, 22, 17),
                (second["deployment"], "north", "green", "schedule", 20, 26, 20),
                (second["asset"], "west", "green", "catalog", 17, 25, 19)):
            self.assertEqual(dict(status="reported", predecessorSha256=digest(before), teamSha256=digest(after),
                                  sourceSha256=digest(source), validFrom=start, validUntil=end, knownAt=known), row)
        for key, status in (("gap", "partial"), ("late", "partial"), ("restricted", "restricted"),
                            ("mismatch", "unknown"), ("conflict", "conflict")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("prior", results[key])

    def test_scope_and_time(self):
        data, kw = successor_inputs()
        a, b, c = kw["transfers"]

        def query(**patch):
            return query_cut_retry_target_team_successors(data, **dict(kw, **patch))

        self.assertEqual(digest(json.dumps(kw["component_teams_page"], sort_keys=True)),
                         query()["componentTeamsSha256"])
        self.assertEqual(query(), query(transfers=[c, a, b]))
        self.assertEqual("unregistered", query(investigation_at=22)["prior"]["successors"][0]["deployment"]["status"])
        self.assertEqual("partial", query(investigation_at=14)["status"])
        self.assertEqual("conflict", query(transfers=[b, b])["status"])
        self.assertEqual("predecessor_mismatch", query(transfers=[replace(c, predecessor="west")])["reason"])
        for key in ("deployment_owner_grants", "target_owner_grants", "retry_execution_grants"):
            self.assertEqual("restricted", query(**{key: set()})["status"])
        access = b.access
        request = access.call.parent
        grant = (request.execution, access.asset, access.generation, "asset")
        self.assertEqual("restricted", query(transfer_grants=kw["transfer_grants"] - {grant})["status"])
        changed = [replace(access, generation="beta"), replace(access, asset=("region", "queue", "jobs2"))]
        for field in ("organization", "environment", "deployment", "build"):
            other = replace(request, execution=replace(request.execution, **{field: "different"}))
            changed.append(replace(access, call=replace(access.call, parent=other)))
        for item in changed:
            result = query(transfers=[a, replace(b, access=item), c])
            self.assertEqual("transfer_scope_mismatch", result["reason"])
            self.assertNotIn("following", result)
