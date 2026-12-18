from dataclasses import replace
import json
import unittest

from tests.test_cut_retry_target_team_successors import digest, successor_inputs
from jjamtong.tools.evidence_web.flow_join import (
    RetryDutyShift, query_cut_retry_successor_duty, query_cut_retry_target_team_successors,
)


def duty_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_retry_component_target_teams": evidence["componentDependencyCutRetryComponentTargetTeams"]})
    data, kw = successor_inputs(previous)
    page = (query_cut_retry_target_team_successors(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_retry_target_team_successors"]["converging"])
    a, b = kw["component_accesses"]
    shifts = [RetryDutyShift(a, "deployment", "blue", "night", "rotation", 16, 20, 16),
              RetryDutyShift(a, "deployment", "blue", "morning", "rotation", 20, 28, 20),
              RetryDutyShift(b, "deployment", "green", "release-desk", "roster", 18, 24, 17),
              RetryDutyShift(b, "asset", "green", "asset-desk", "catalog", 19, 22, 19)]
    grants = {(s.access.call.parent.execution, s.access.asset, s.access.generation, s.role, digest(s.team))
              for s in shifts}
    return data, dict(kw, successors_page=page, duty_shifts=shifts, duty_grants=grants, duty_coverage="complete")


def sample(evidence=None):
    data, kw = duty_inputs(evidence)
    shifts = kw["duty_shifts"]

    def query(**changes):
        return query_cut_retry_successor_duty(data, **dict(kw, **changes))

    return dict(actual=query_cut_retry_successor_duty(data), converging=query(),
                gap=query(duty_shifts=shifts[:-1]), restricted=query(duty_grants=set()),
                mismatch=query(successors_page={}),
                late=query(duty_shifts=shifts[:-1] + [replace(shifts[-1], known_at=21)]),
                conflict=query(duty_shifts=shifts + [shifts[-1]]))


class RetrySuccessorDutyTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = duty_inputs()
        self.shifts = self.kw["duty_shifts"]

    def query(self, **changes):
        return query_cut_retry_successor_duty(self.data, **dict(self.kw, **changes))

    def test_group_at_boundary_and_same_team_distinct_roles(self):
        results = sample()
        self.assertEqual(dict(origin="recorded", status="unknown", reason="missing_scope"), results["actual"])
        page = results["converging"]
        self.assertEqual(("complete", 20), (page["status"], page["investigationAt"]))
        self.assertEqual(digest(json.dumps(self.kw["successors_page"], sort_keys=True)), page["successorsSha256"])
        self.assertEqual(page, self.query(duty_shifts=self.shifts[::-1]))
        first, = page["prior"]["duties"]
        second, = page["following"]["duties"]
        self.assertEqual((digest("x"), digest("y")), (first["accessReferenceSha256"], second["accessReferenceSha256"]))
        self.assertEqual({"status": "unregistered"}, first["asset"])
        for row, team, group, source, start, end, known in (
                (first["deployment"], "blue", "morning", "rotation", 20, 28, 20),
                (second["deployment"], "green", "release-desk", "roster", 18, 24, 17),
                (second["asset"], "green", "asset-desk", "catalog", 19, 22, 19)):
            self.assertEqual(dict(status="reported", teamSha256=digest(team), groupSha256=digest(group),
                                  sourceSha256=digest(source), validFrom=start, validUntil=end, knownAt=known), row)
        self.assertNotIn("release-desk", json.dumps(page))
        for name, status in (("gap", "partial"), ("restricted", "restricted"), ("mismatch", "unknown"),
                             ("late", "partial"), ("conflict", "conflict")):
            self.assertEqual(status, results[name]["status"])
            self.assertNotIn("prior", results[name])
            self.assertNotIn("groupSha256", json.dumps(results[name]))

    def test_replay_and_revocation(self):
        page = self.kw["successors_page"]
        for patch in (dict(componentTeamsSha256="0"*64), dict(investigationAt=21), dict(prior={}),
                      dict(following=None), dict(investigationAt=20.0), dict(invalid=set())):
            result = self.query(successors_page=dict(page, **patch))
            self.assertEqual("unverified_successors", result["reason"])
        self.assertEqual("unverified_successors", self.query(transfers=[])["reason"])
        for key in ("transfer_grants", "deployment_owner_grants", "target_owner_grants", "retry_execution_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, self.query(**{key: set()}))
        for grant in self.kw["duty_grants"]:
            self.assertEqual({"origin": "synthetic", "status": "restricted"},
                             self.query(duty_grants=self.kw["duty_grants"] - {grant}))

    def test_unregistered_and_scope(self):
        context = {k: v for k, v in self.kw.items() if not k.startswith("duty_") and k != "successors_page"}
        page = query_cut_retry_target_team_successors(self.data, **dict(context, transfers=[]))
        result = self.query(transfers=[], successors_page=page, duty_shifts=[], duty_grants=set())
        self.assertNotIn("groupSha256", json.dumps(result))
        self.assertEqual({"status": "unregistered"}, result["following"]["duties"][0]["deployment"])
        shift = self.shifts[-1]
        access = shift.access
        request = access.call.parent
        mismatches = [replace(access, generation="new"), replace(access, asset=("site", "host", "x"))]
        for key in ("organization", "environment", "deployment", "resource", "build"):
            value = ("other", "resource") if key == "resource" else "different"
            other = replace(request, execution=replace(request.execution, **{key: value}))
            mismatches.append(replace(access, call=replace(access.call, parent=other)))
        for other in [replace(shift, team="blue")] + [replace(shift, access=a) for a in mismatches]:
            result = self.query(duty_shifts=self.shifts[:-1] + [other])
            self.assertEqual("duty_scope_mismatch", result["reason"])
            self.assertNotIn("following", result)

    def test_coverage_and_malformed_or_stale_rows(self):
        shift = self.shifts[-1]
        for change in (dict(source=" "), dict(group=""), dict(valid_from=True), dict(known_at=-1),
                       dict(valid_until=19), dict(valid_until=20), dict(valid_from=21), dict(role="unknown")):
            result = self.query(duty_shifts=self.shifts[:-1] + [replace(shift, **change)])
            self.assertEqual("duty_gap", result["reason"])
        for patch in (dict(duty_coverage="partial"), dict(duty_shifts=None), dict(duty_shifts=[shift]*101)):
            self.assertEqual("duty_gap", self.query(**patch)["reason"])
