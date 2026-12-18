from dataclasses import replace
import unittest

from tests.test_dependency_edge_impact import digest, edge_impact_sample, select_root
from tests.test_recurrence_dependency_change import dependency_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_dependency_component_delta, query_dependency_component_paths, query_dependency_edge_changes,
    query_dependency_edge_impact, query_dependency_root_changes, query_dependency_version_assets,
    query_recurrence_dependency_change,
)


def version_assets_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_edge_changes": evidence["componentDependencyEdgeChanges"]})
    data, kw = edge_impact_sample(previous)
    page = (query_dependency_edge_impact(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_dependency_edge_impact"]["synthetic"])
    return data, dict(kw, edge_impact_page=page, reached_version_sha256=digest("1"))


def version_assets_results(evidence):
    data, kw = version_assets_sample(evidence)
    first, *rest = kw["dependency_uses"]

    def query(**patch):
        return query_dependency_version_assets(data, **dict(kw, **patch))

    return dict(actual=query_dependency_version_assets(data), synthetic=query(),
                beforeOnly=query(reached_version_sha256=digest("2")),
                afterOnly=query(reached_version_sha256=digest("3")),
                missing=query(dependency_uses=rest), restricted=query(dependency_grants=set()),
                late=query(dependency_uses=[replace(first, link=replace(first.link, collected_at=13)), *rest]),
                conflict=query(dependency_uses=[first, replace(first, link=replace(first.link, source="alt")), *rest]),
                mismatch=query(edge_impact_page={}))


class VersionAssetsTest(unittest.TestCase):
    def test_version_and_binding(self):
        results = version_assets_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual("both", page["observation"])
        for field in ("execution", "runtimeImpact", "causation"):
            self.assertEqual("unknown", page[field])
        for side, other, zone, at, count in (("before", "after", "blue", 9, 1),
                                             ("after", "before", "green", 12, 2)):
            call = page[side]["call"]
            self.assertEqual(at, call["occurredAt"])
            self.assertEqual(digest(zone), call["deploymentSha256"])
            self.assertEqual(digest("registry-"+zone), call["assetSourceSha256"])
            self.assertEqual(digest("probe-"+zone), call["linkSourceSha256"])
            single = results[side+"Only"]
            self.assertEqual(side+"_only", single["observation"])
            self.assertEqual({"status": "not_observed"}, single[other])
            self.assertEqual(count, single[side]["bypass"])
            self.assertEqual(call, single[side]["call"])
        for case, status in (("restricted", "restricted"), ("missing", "partial"), ("late", "partial"),
                             ("conflict", "conflict"), ("mismatch", "unknown")):
            self.assertEqual(status, results[case]["status"])
            self.assertFalse({"before", "after", "selectedEdge"} & results[case].keys())

    def test_shared_asset_and_no_bypass(self):
        data, kw = version_assets_sample()
        first, second, *rest = kw["dependency_uses"]
        second = replace(second, claim=replace(second.claim, resource=first.claim.resource))
        uses = [first, second, *rest]
        # Replay the request pair with a shared asset and one alternate path removed.
        _, args = dependency_sample()
        args.update(dependency_uses=uses, dependency_grants={(u.link.execution, u.claim.resource, u.generation)
                                                           for u in uses})
        dependency = query_recurrence_dependency_change(data, **args)
        group = next(row for row in dependency["services"] if row["observation"] == "both")
        args.update(dependency_page=dependency, service_sha256=group["serviceSha256"],
                    before_call=group["before"][0], after_call=group["after"][0],
                    inventories=kw["inventories"], inventory_grants=kw["inventory_grants"])
        delta = query_dependency_component_delta(data, **args)
        args.update(delta_page=delta, selected_dependency_component=kw["selected_dependency_component"],
                    declarations=[replace(g, edges=g.edges[:3]) for g in kw["declarations"]],
                    declaration_grants=kw["declaration_grants"])
        args["paths_page"] = query_dependency_component_paths(data, **args)
        roots = query_dependency_root_changes(data, **args)
        args.update(roots_page=roots, selected_dependency_root=select_root(roots, "org.c"))
        edges = query_dependency_edge_changes(data, **args)
        args.update(edges_page=edges, selected_dependency_edge=next(e for e in edges["edges"] if e["before"]))
        args["edge_impact_page"] = query_dependency_edge_impact(data, **args)
        page = query_dependency_version_assets(data, reached_version_sha256=digest("1"), **args)
        left, right = page["before"]["call"], page["after"]["call"]
        self.assertEqual(left["assetSha256"], right["assetSha256"])
        for key in ("deploymentSha256", "generationSha256", "buildIdentitySha256", "workloadSha256"):
            self.assertNotEqual(left[key], right[key])
        blocked = query_dependency_version_assets(data, reached_version_sha256=digest("2"), **args)
        self.assertEqual({"status": "no_bypass", "through": 1, "bypass": 0}, blocked["before"])
        self.assertEqual({"status": "not_observed"}, blocked["after"])

    def test_stale_or_unauthorized(self):
        data, kw = version_assets_sample()

        def query(**patch):
            return query_dependency_version_assets(data, **dict(kw, **patch))

        first, *rest = kw["dependency_uses"]
        expired = replace(first, claim=replace(first.claim, valid_from=8, valid_until=9))
        self.assertEqual("missing_dependency_mapping", query(dependency_uses=[expired, *rest])["reason"])
        for key in ("organization", "environment", "build"):
            run = replace(first.link.execution, **{key: "different"})
            wrong = replace(first, link=replace(first.link, execution=run))
            self.assertEqual("missing_dependency_mapping", query(dependency_uses=[wrong, *rest])["reason"])
        for key in ("parent_grants", "dependency_grants", "inventory_grants", "declaration_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{key: set()}))
        for field in ("before", "after", "selectedEdge", "knownAt", "selectedRecurrence"):
            self.assertEqual("unverified_impact", query(edge_impact_page=dict(kw["edge_impact_page"], **{field: None}))["reason"])
        self.assertEqual("unverified_version", query(reached_version_sha256=digest("5"))["reason"])
