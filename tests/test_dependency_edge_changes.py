from dataclasses import replace
import unittest

from tests.test_dependency_root_changes import digest, root_changes_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_dependency_component_paths, query_dependency_edge_changes, query_dependency_root_changes,
)


def select_root(page, namespace):
    return next(row for row in page["roots"] if row["namespaceSha256"] == digest(namespace))


def edge_changes_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_component_paths": evidence["componentDependencyComponentPaths"]})
    data, kw = root_changes_sample(previous)
    page = (query_dependency_root_changes(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_dependency_root_changes"]["synthetic"])
    return data, dict(kw, roots_page=page, selected_dependency_root=select_root(page, "org.c"))


def alternate_routes(data, kw, shared=False):
    graphs = []
    for graph in kw["declarations"]:
        target, root, changed, middle = graph.inventory.components
        edges = ((None, root), (root, middle), (middle, target), (None, changed))
        if shared:
            edges += ((middle, changed),)
        graphs.append(replace(graph, edges=edges))
    args = {k: v for k, v in kw.items() if k not in ("roots_page", "selected_dependency_root", "paths_page")}
    args["declarations"] = graphs
    args["paths_page"] = query_dependency_component_paths(data, **args)
    roots = query_dependency_root_changes(data, **args)
    return query_dependency_edge_changes(data, **args, roots_page=roots,
                                         selected_dependency_root=select_root(roots, "org.c"))


def edge_changes_results(evidence):
    data, kw = edge_changes_sample(evidence)
    a, b = kw["declarations"]

    def query(**patch):
        return query_dependency_edge_changes(data, **dict(kw, **patch))

    return dict(actual=query_dependency_edge_changes(data), synthetic=query(),
                rerouted=alternate_routes(data, kw), missing=query(declarations=[a]),
                late=query(declarations=[a, replace(b, known_at=13)]),
                conflict=query(declarations=[a, b, replace(a, edges=())]),
                restricted=query(declaration_grants=set()), mismatch=query(roots_page={}))


class EdgeChangesTest(unittest.TestCase):
    def test_edges_and_sources(self):
        result = edge_changes_results(None)
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["synthetic"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["execution"], page["causation"]))
        self.assertEqual(2, len(page["edges"]))
        for side, version, source in (("before", "2", "left"), ("after", "3", "right")):
            self.assertTrue(page[side]["cycleDetected"])
            self.assertEqual(digest("graph-"+source), page[side]["declarations"][0]["sourceSha256"])
            edge, = [row for row in page["edges"] if row[side]]
            self.assertEqual(digest(version), edge["child"]["versionSha256"])
            self.assertEqual(side+"_only", edge["observation"])
        rerouted = result["rerouted"]
        self.assertFalse(rerouted["selectedRoot"]["changed"])
        self.assertEqual(4, len(rerouted["edges"]))
        for side, ns in (("before", "org.b"), ("after", "org.d")):
            incoming, = [e for e in rerouted["edges"] if e[side] and e["parent"]["nameSha256"] == digest("common")]
            self.assertEqual(digest(ns), incoming["child"]["namespaceSha256"])
            self.assertEqual(side+"_only", incoming["observation"])
        for case, status in (("missing", "partial"), ("late", "partial"), ("conflict", "conflict"),
                             ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, result[case]["status"])
            self.assertNotIn("edges", result[case])
            self.assertNotIn("before", result[case])

    def test_direct_common_and_shared(self):
        data, kw = edge_changes_sample()
        direct = select_root(kw["roots_page"], "org.a")
        page = query_dependency_edge_changes(data, **dict(kw, selected_dependency_root=direct))
        self.assertEqual([], page["edges"])
        self.assertEqual(1, page["selectedRoot"]["before"][0]["pathCount"])
        shared = alternate_routes(data, kw, shared=True)
        self.assertEqual([1, 1, 2], sorted(e["before"] for e in shared["edges"] if e["before"]))
        a, b = kw["declarations"]
        graphs = []
        for graph in (a, b):
            target, root, changed, _ = graph.inventory.components
            graphs.append(replace(graph, edges=((None, root), (root, target), (None, changed))))
        for key in ("paths_page", "roots_page", "selected_dependency_root"):
            del kw[key]
        kw["declarations"] = graphs
        kw["paths_page"] = query_dependency_component_paths(data, **kw)
        roots = query_dependency_root_changes(data, **kw)
        page = query_dependency_edge_changes(data, **kw, roots_page=roots,
                                             selected_dependency_root=select_root(roots, "org.c"))
        edge, = page["edges"]
        self.assertEqual(("both", 1, 1), (edge["observation"], edge["before"], edge["after"]))

    def test_scope_and_proof(self):
        data, kw = edge_changes_sample()
        a, b = kw["declarations"]

        def query(**patch):
            return query_dependency_edge_changes(data, **dict(kw, **patch))

        for field in ("organization", "environment", "build"):
            other = replace(b.inventory.execution, **{field: "other"})
            wrong = replace(b, inventory=replace(b.inventory, execution=other))
            self.assertEqual("missing_declarations", query(declarations=[a, wrong])["reason"])
        for field in ("dependency_grants", "inventory_grants", "declaration_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{field: set()}))
        for field in ("before", "after", "knownAt", "selectedPeerFailure", "selectedRecurrence", "serviceSha256"):
            self.assertEqual("unverified_roots", query(roots_page=dict(kw["roots_page"], **{field: None}))["reason"])
        self.assertEqual("unverified_paths", query(paths_page={})["reason"])
        self.assertEqual("unverified_root", query(selected_dependency_root={})["reason"])
        self.assertEqual("declaration_gap", query(declarations=[a, replace(b, edges=b.edges*17)])["reason"])
