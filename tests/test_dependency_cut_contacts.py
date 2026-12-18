from dataclasses import replace
import unittest

from tests.test_dependency_cut_assets import cut_sample, digest, version
from jjamtong.tools.evidence_web.flow_join import (
    DeploymentTeamClaim, query_dependency_common_edges, query_dependency_component_paths,
    query_dependency_cut_assets, query_dependency_cut_contacts,
)


def contact_inputs(kw, page):
    teams, owners, grants = [], [], set()
    for use, side in zip(kw["dependency_uses"], ("before", "after")):
        run, call = use.link.execution, page[side]["call"]
        at = call["occurredAt"]
        team = DeploymentTeamClaim(run.organization, run.environment, run.service, run.deployment,
                                   run.build, "team-" + side, "roster-" + side, at, at + 1, at)
        teams.append((run, team))
        owners.append((run, use.generation, replace(use.claim, owner="storage", source="catalog-" + side)))
        grants.add((run, call["assetSha256"], call["generationSha256"]))
    return dict(kw, cut_page=page, cut_teams=teams, cut_owners=owners, cut_coverage="complete",
                cut_team_grants={run for run, _ in teams}, cut_owner_grants=grants)


def cut_contacts_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_common_edges": evidence["componentDependencyCommonEdges"]})
    data, kw = cut_sample(previous)
    page = (query_dependency_cut_assets(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_dependency_cut_assets"]["converging"])
    return data, contact_inputs(kw, page)


def compare_rosters(bypass):
    data, kw = cut_sample()
    for key in ("paths_page", "common_page", "selected_cut", "selected_side", "reached_version_sha256"):
        kw.pop(key)
    graphs = []
    for i, graph in enumerate(kw["declarations"]):
        shared, middle, changed, _ = graph.inventory.components
        edges = ((None, middle), (middle, shared), (middle, changed))
        if bypass and i:
            edges += ((None, shared),)
        graphs.append(replace(graph, edges=edges))
    kw["declarations"] = graphs
    kw["paths_page"] = query_dependency_component_paths(data, **kw)
    page = query_dependency_common_edges(data, **kw)
    edge, = version(page, "before", "1")["commonEdges"]
    kw.update(common_page=page, selected_side="before", reached_version_sha256=digest("1"), selected_cut=edge)
    args = contact_inputs(kw, query_dependency_cut_assets(data, **kw))
    return query_dependency_cut_contacts(data, **args)


def cut_contacts_results(evidence):
    data, kw = cut_contacts_sample(evidence)
    run, team = kw["cut_teams"][1]
    _, generation, owner = kw["cut_owners"][1]

    def query(**patch):
        return query_dependency_cut_contacts(data, **dict(kw, **patch))

    return dict(actual=query_dependency_cut_contacts(data), converging=query(),
                both=compare_rosters(False), partialBypass=compare_rosters(True),
                gap=query(cut_teams=[]), mismatch=query(cut_page={}),
                conflict=query(cut_owners=kw["cut_owners"] + [(run, generation, replace(owner, owner="other"))]),
                late=query(cut_teams=[(run, replace(team, collected_at=13))]),
                restricted=query(cut_owner_grants=set()))


class CutContactsTest(unittest.TestCase):
    def test_required_only(self):
        results = cut_contacts_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual({"after"}, set(page["contacts"]))
        self.assertEqual("unknown", page["serviceTeamChange"])
        row = page["contacts"]["after"]
        self.assertEqual([digest("3")], row["requiredVersions"])
        self.assertEqual(digest("green"), row["call"]["deploymentSha256"])
        self.assertEqual(digest("team-after"), row["serviceTeams"][0]["teamSha256"])
        self.assertEqual(digest("roster-after"), row["serviceTeams"][0]["sourceSha256"])
        self.assertEqual(digest("catalog-after"), row["assetOwners"][0]["sourceSha256"])
        for field in ("execution", "causation", "runtimeImpact", "actualOwnership"):
            self.assertEqual("unknown", page[field])
        self.assertEqual("changed", results["both"]["serviceTeamChange"])
        self.assertEqual("unchanged", results["both"]["assetOwnerChange"])
        self.assertEqual({"before"}, set(results["partialBypass"]["contacts"]))
        self.assertEqual("unknown", results["partialBypass"]["assetOwnerChange"])
        for key, reason in (("gap", "contact_gap"), ("mismatch", "unverified_cut_assets"),
                            ("late", "late_contact"), ("conflict", "conflicting_cut_contacts")):
            self.assertEqual(reason, results[key]["reason"])
            self.assertNotIn("contacts", results[key])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_isolate_shared_asset_and_build(self):
        data, kw = cut_contacts_sample()
        run, generation, owner = kw["cut_owners"][1]
        team = kw["cut_teams"][1][1]

        def query(**patch):
            return query_dependency_cut_contacts(data, **dict(kw, **patch))

        for field in ("organization", "deployment", "service", "environment"):
            other = replace(run, **{field: "elsewhere"})
            shared = (other, generation, replace(owner, owner="outsider", **{field: "elsewhere"}))
            self.assertEqual(query(), query(cut_owners=[shared] + kw["cut_owners"]))
            self.assertEqual("partial", query(cut_owners=[shared])["status"])
            self.assertEqual("contact_scope_mismatch", query(
                cut_owners=[(run, generation, shared[2])])["reason"])
        self.assertEqual("partial", query(cut_owners=[(run, "retired", owner)])["status"])
        self.assertEqual("partial", query(cut_teams=[(run, replace(team, request_build="old"))])["status"])
        expired = replace(team, valid_from=0, valid_until=team.valid_from)
        self.assertEqual("partial", query(cut_teams=[(run, expired)])["status"])
        for field in ("cut_team_grants", "dependency_grants", "inventory_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), query(**{field: set()}))
