from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_dependency_component_delta import component_delta_sample
from jjamtong.tools.evidence_web.flow_join import (
    DependencyDeclarations, query_dependency_component_delta, query_dependency_component_paths,
)


def component_paths_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_recurrence_dependency_change": evidence["componentRecurrenceDependencyChange"]})
    data, kw = component_delta_sample(previous)
    delta = (query_dependency_component_delta(data, **kw) if evidence is None else
             evidence["parallel"]["pm_core_dependency_component_delta"]["synthetic"])
    selected = next(row for row in delta["components"] if row["change"] == "version_changed")
    graphs = []
    for inventory in kw["inventories"]:
        shared, middle, changed, other = inventory.components
        edges = ((None, shared), (None, middle), (middle, changed), (changed, middle),
                 (None, other), (other, changed))
        graphs.append(DependencyDeclarations(inventory, "graph-"+inventory.source, inventory.known_at, edges, True))
    return data, dict(kw, delta_page=delta, selected_dependency_component=selected, declarations=graphs,
                      declaration_grants=kw["inventory_grants"])


def component_paths_results(evidence):
    data, kw = component_paths_sample(evidence)
    a, b = kw["declarations"]

    def query(**patch):
        return query_dependency_component_paths(data, **dict(kw, **patch))

    return dict(actual=query_dependency_component_paths(data), synthetic=query(),
                missing=query(declarations=[a]), late=query(declarations=[a, replace(b, known_at=13)]),
                gap=query(declarations=[a, replace(b, edges=b.edges[:2])]),
                conflict=query(declarations=[a, b, replace(a, edges=())]),
                restricted=query(declaration_grants=set()), mismatch=query(delta_page={}))


class ComponentPathsTest(unittest.TestCase):
    def test_paths_and_provenance(self):
        result = component_paths_results(None)
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["synthetic"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["execution"], page["causation"]))
        digest = lambda value: sha256(value.encode()).hexdigest()
        for side, version, source in (("before", "2", "left"), ("after", "3", "right")):
            row = page[side]
            self.assertTrue(row["cycleDetected"])
            self.assertEqual(digest("graph-"+source), row["declarations"][0]["sourceSha256"])
            self.assertEqual(digest(source), row["inventories"][0]["sourceSha256"])
            paths = row["paths"]
            self.assertCountEqual(["direct", "transitive", "transitive"], [p["kind"] for p in paths])
            self.assertCountEqual([digest("1"), digest(version), digest(version)],
                                  [p["nodes"][-1]["versionSha256"] for p in paths])
            self.assertTrue(all(p["nodes"][-1]["namespaceSha256"] == digest("org.a") for p in paths))
        for case, status in (("gap", "partial"), ("missing", "partial"), ("late", "partial"),
                             ("conflict", "conflict"), ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, result[case]["status"])
            self.assertNotIn("before", result[case])
            self.assertNotIn("after", result[case])

    def test_scope_and_topology(self):
        data, kw = component_paths_sample()
        a, b = kw["declarations"]

        def query(**patch):
            return query_dependency_component_paths(data, **dict(kw, **patch))

        self.assertEqual(query(), query(declarations=[b, replace(a, edges=a.edges[::-1])]))
        for field in ("organization", "environment", "build"):
            other = replace(b.inventory.execution, **{field: "other"})
            wrong = replace(b, inventory=replace(b.inventory, execution=other))
            self.assertEqual("missing_declarations", query(declarations=[a, wrong])["reason"])
        for field in ("dependency_grants", "inventory_grants", "declaration_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{field: set()}))
        for patch in ({"selected_component": {}}, {"selected_dependency_component": {}},
                      {"delta_page": dict(kw["delta_page"], beforeCall={})}):
            self.assertEqual("unverified_component", query(**patch)["reason"])
        shared, middle, changed, other = b.inventory.components
        graph = replace(b, edges=((None, shared), (None, other), (other, middle), (middle, changed)))
        after = query(declarations=[a, graph])["after"]
        self.assertFalse(after["cycleDetected"])
        self.assertEqual([1, 3], sorted(len(p["nodes"]) for p in after["paths"]))
