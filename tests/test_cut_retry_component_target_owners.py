from dataclasses import replace
import json
import unittest

from tests.test_cut_retry_component_targets import digest, target_inputs
from jjamtong.tools.evidence_web.flow_join import (
    ComponentTargetOwner, _access_owner, query_cut_retry_component_targets,
    query_cut_retry_component_target_owners,
)


def owner_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_retry_component_calls": evidence["componentDependencyCutRetryComponentCalls"]})
    data, kw = target_inputs(previous)
    page = (query_cut_retry_component_targets(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_retry_component_targets"]["converging"])
    a, b = kw["component_accesses"]
    first = ComponentTargetOwner(a.organization, a.environment, a.asset, a.generation,
                                 "east", "catalog", 10, 14, 12)
    second = replace(first, team="west", valid_from=14, valid_until=20, known_at=15)
    return data, dict(kw, component_targets_page=page, target_owners=[first, second],
                      target_owner_grants=set(kw["component_target_grants"]), target_owner_coverage="complete")


def sample(evidence=None):
    data, kw = owner_inputs(evidence)
    first, second = kw["target_owners"]
    a, b = kw["component_accesses"]
    swapped = [a, replace(b, generation="beta")]
    replay = {k: v for k, v in kw.items() if not k.startswith("target_owner") and k != "component_targets_page"}
    page = (query_cut_retry_component_targets(data, **dict(replay, component_accesses=swapped))
            if evidence is None else evidence["parallel"]["pm_core_cut_retry_component_targets"]["replacement"])

    def query(**patch):
        return query_cut_retry_component_target_owners(data, **dict(kw, **patch))

    return dict(actual=query_cut_retry_component_target_owners(data), converging=query(),
                replacement=query(component_accesses=swapped, component_targets_page=page,
                                  target_owners=[first, replace(second, generation="beta")]),
                unregistered=query(target_owners=[first]), gap=query(target_owner_coverage="partial"),
                restricted=query(target_owner_grants=set()), mismatch=query(component_targets_page={}),
                late=query(target_owners=[first, replace(second, known_at=16)]),
                conflict=query(target_owners=[first, second, replace(second, team="north")]))


class TargetOwnerTest(unittest.TestCase):
    def test_comparison(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["converging"]
        self.assertEqual("team_changed", page["relation"])
        self.assertEqual("unknown", page["serviceTeam"])
        self.assertEqual("target_replaced", result["replacement"]["relation"])
        for side, team, start, end, known, ref in (("prior", "east", 10, 14, 12, "x"),
                                                 ("following", "west", 14, 20, 15, "y")):
            self.assertEqual([dict(accessSourceSha256=digest("audit"), accessReferenceSha256=digest(ref),
                                   status="reported", teamSha256=digest(team), claims=[
                                       dict(validFrom=start, validUntil=end, knownAt=known,
                                            sourceSha256=digest("catalog"))])], page[side]["owners"])
        self.assertEqual("unregistered", result["unregistered"]["following"]["owners"][0]["status"])
        self.assertEqual("unknown", result["unregistered"]["relation"])
        for key, status in (("gap", "partial"), ("restricted", "restricted"), ("mismatch", "unknown"),
                            ("late", "partial"), ("conflict", "conflict")):
            self.assertEqual(status, result[key]["status"])
            self.assertNotIn("prior", result[key])

    def test_scope_and_intervals(self):
        data, kw = owner_inputs()
        first, second = kw["target_owners"]

        def query(**patch):
            return query_cut_retry_component_target_owners(data, **dict(kw, **patch))

        self.assertEqual(digest(json.dumps(kw["component_targets_page"], sort_keys=True)),
                         query()["componentTargetsSha256"])
        self.assertEqual(query(), query(target_owners=[second, first, first]))
        self.assertEqual("same_team", query(target_owners=[replace(first, valid_until=18)])["relation"])
        for patch in (dict(organization="other"), dict(environment="other"), dict(generation="beta"),
                      dict(asset=("region", "topic", "jobs")), dict(source=""), dict(valid_from=True)):
            self.assertNotIn("prior", query(target_owners=[replace(first, **patch), second]))
        for grant in ("component_target_grants", "component_call_grants"):
            self.assertEqual("restricted", query(**{grant: set()})["status"])
        crossing = replace(kw["component_accesses"][0], ended_at=15)
        self.assertEqual(dict(status="partial", reason="owner_boundary_during_access"),
                         _access_owner(crossing, [first, second], 15))
