from dataclasses import replace
import unittest

from tests.test_dependency_edge_changes import digest, edge_changes_sample, select_root
from jjamtong.tools.evidence_web.flow_join import (
    query_dependency_component_paths, query_dependency_edge_changes,
    query_dependency_edge_impact, query_dependency_root_changes,
)


def edge_impact_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_root_changes": evidence["componentDependencyRootChanges"]})
    data, kw = edge_changes_sample(previous)
    page = (query_dependency_edge_changes(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_dependency_edge_changes"]["synthetic"])
    selected = next(row for row in page["edges"] if row["before"])
    return data, dict(kw, edges_page=page, selected_dependency_edge=selected)


def edge_impact_results(evidence):
    data, kw = edge_impact_sample(evidence)
    a, b = kw["declarations"]

    def query(**patch):
        return query_dependency_edge_impact(data, **dict(kw, **patch))

    return dict(actual=query_dependency_edge_impact(data), synthetic=query(),
                missing=query(declarations=[a]), late=query(declarations=[a, replace(b, known_at=13)]),
                conflict=query(declarations=[a, b, replace(a, edges=())]),
                restricted=query(declaration_grants=set()), mismatch=query(edges_page={}))


def topology(shared):
    data, kw = edge_changes_sample()
    for key in ("paths_page", "roots_page", "selected_dependency_root"):
        del kw[key]
    graphs = []
    for graph in kw["declarations"]:
        first, root, changed, other = graph.inventory.components
        edges = ((None, root), (root, first), (first, changed))
        if shared:
            edges += ((None, other), (other, first), (other, changed))
        graphs.append(replace(graph, edges=edges))
    kw["declarations"] = graphs
    kw["paths_page"] = query_dependency_component_paths(data, **kw)
    roots = query_dependency_root_changes(data, **kw)
    kw.update(roots_page=roots, selected_dependency_root=select_root(roots, "org.c"))
    page = query_dependency_edge_changes(data, **kw)
    selected = next(row for row in page["edges"] if row["child"]["versionSha256"] == digest("2"))
    return query_dependency_edge_impact(data, edges_page=page, selected_dependency_edge=selected, **kw)


class EdgeImpactTest(unittest.TestCase):
    def test_alternatives_and_direct(self):
        results = edge_impact_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual("before_only", page["selectedEdge"]["observation"])
        for key in ("execution", "causation", "runtimeImpact"):
            self.assertEqual("unknown", page[key])
        for side, version, source, counts in (("before", "2", "left", (1, 1)),
                                              ("after", "3", "right", (0, 2))):
            self.assertTrue(page[side]["cycleDetected"])
            self.assertEqual(digest("graph-"+source), page[side]["declarations"][0]["sourceSha256"])
            rows = {row["reachedVersionSha256"]: row for row in page[side]["versions"]}
            direct, = rows[digest("1")]["roots"]
            self.assertEqual(("direct", 0, 1), (direct["kind"], direct["through"], direct["bypass"]))
            target = rows[digest(version)]
            self.assertEqual(counts, (target["through"], target["bypass"]))
            self.assertTrue(target["remainingDeclaredPath"])
            self.assertEqual(2, len(target["roots"]))
        for case, status in (("late", "partial"), ("missing", "partial"), ("restricted", "restricted"),
                             ("conflict", "conflict"), ("mismatch", "unknown")):
            self.assertEqual(status, results[case]["status"])
            self.assertNotIn("before", results[case])
            self.assertNotIn("selectedEdge", results[case])

    def test_other_roots_sharing_a_segment(self):
        for shared, counts in ((False, (1, 0)), (True, (2, 1))):
            page = topology(shared)
            target = next(r for r in page["before"]["versions"] if r["reachedVersionSha256"] == digest("2"))
            self.assertEqual(counts, (target["through"], target["bypass"]))
            self.assertEqual(shared, target["remainingDeclaredPath"])
            if shared:
                self.assertCountEqual([(1, 0), (1, 1)], [(r["through"], r["bypass"]) for r in target["roots"]])

    def test_scope_and_selection(self):
        data, kw = edge_impact_sample()

        def query(**patch):
            return query_dependency_edge_impact(data, **dict(kw, **patch))

        a, b = kw["declarations"]
        for key in ("organization", "environment", "build"):
            other = replace(b.inventory.execution, **{key: "other"})
            wrong = replace(b, inventory=replace(b.inventory, execution=other))
            self.assertEqual("missing_declarations", query(declarations=[a, wrong])["reason"])
        for key in ("dependency_grants", "inventory_grants", "declaration_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{key: set()}))
        edge = kw["selected_dependency_edge"]
        reverse = dict(edge, parent=edge["child"], child=edge["parent"])
        self.assertEqual("unverified_edge", query(selected_dependency_edge=reverse)["reason"])
        for key in ("namespaceSha256", "nameSha256", "versionSha256"):
            wrong = dict(edge, parent=dict(edge["parent"], **{key: digest("other")}))
            self.assertEqual("unverified_edge", query(selected_dependency_edge=wrong)["reason"])
        for key in ("knownAt", "before", "after", "serviceSha256", "selectedPeerFailure", "selectedRecurrence"):
            wrong = dict(kw["edges_page"], **{key: None})
            self.assertEqual("unverified_edges", query(edges_page=wrong)["reason"])
        self.assertEqual("unverified_paths", query(paths_page={})["reason"])
        self.assertEqual("declaration_gap", query(declarations=[a, replace(b, edges=b.edges*17)])["reason"])
