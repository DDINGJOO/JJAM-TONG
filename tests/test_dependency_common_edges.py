from dataclasses import replace
import unittest

from tests.test_dependency_root_changes import digest, root_changes_sample
from jjamtong.tools.evidence_web.flow_join import query_dependency_common_edges, query_dependency_component_paths


def common_edges_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_component_paths": evidence["componentDependencyComponentPaths"]})
    return root_changes_sample(previous)


def common_edges_results(evidence):
    data, kw = common_edges_sample(evidence)
    a, b = kw["declarations"]

    def query(**patch):
        return query_dependency_common_edges(data, **dict(kw, **patch))

    shared, middle, changed, other = b.inventory.components
    merged = replace(b, edges=((None, shared), (None, middle), (None, other),
                               (other, middle), (middle, changed), (middle, shared)))
    args = dict(kw, declarations=[a, merged])
    args.pop("paths_page")
    merged_page = query_dependency_component_paths(data, **args)
    nodes = b.inventory.components
    dense = replace(b, edges=tuple((x, y) for x in (None,) + nodes for y in nodes))
    return dict(actual=query_dependency_common_edges(data), synthetic=query(),
                converging=query(declarations=[a, merged], paths_page=merged_page),
                missing=query(declarations=[a]), late=query(declarations=[a, replace(b, known_at=13)]),
                conflict=query(declarations=[a, b, replace(a, edges=())]),
                limit=query(declarations=[a, dense]), restricted=query(declaration_grants=set()),
                mismatch=query(paths_page={}))


def version(page, side, number):
    return next(r for r in page[side]["versions"] if r["reachedVersionSha256"] == digest(number))


class CommonEdgesTest(unittest.TestCase):
    def test_independent_roots_and_direct_declaration(self):
        result = common_edges_results(None)
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["synthetic"]
        for key in ("execution", "causation", "runtimeImpact"):
            self.assertEqual("unknown", page[key])
        for side, old, absent, source in (("before", "2", "3", "left"), ("after", "3", "2", "right")):
            self.assertEqual(digest("graph-" + source), page[side]["declarations"][0]["sourceSha256"])
            self.assertEqual("direct", version(page, side, "1")["status"])
            self.assertEqual("not_observed", version(page, side, absent)["status"])
            row = version(page, side, old)
            self.assertEqual(("no_common_edge", 2, []), (row["status"], row["pathCount"], row["commonEdges"]))
        merged = result["converging"]
        row = version(merged, "after", "3")
        self.assertEqual(("common", 2), (row["status"], row["pathCount"]))
        edge, = row["commonEdges"]
        self.assertEqual(digest("org.c"), edge["parent"]["namespaceSha256"])
        self.assertEqual(digest("3"), edge["child"]["versionSha256"])
        direct = version(merged, "after", "1")
        self.assertEqual(("direct", 3, []), (direct["status"], direct["pathCount"], direct["commonEdges"]))

    def test_incomplete_graphs_never_report_a_cut(self):
        result = common_edges_results(None)
        for case, reason in (("missing", "missing_declarations"), ("late", "late_declarations"),
                             ("limit", "path_limit"), ("conflict", "conflicting_declarations"),
                             ("mismatch", "unverified_paths")):
            self.assertEqual(reason, result[case]["reason"])
            self.assertFalse({"before", "after"} & result[case].keys())

    def test_stale_scope_and_revocation(self):
        data, kw = common_edges_sample()
        a, b = kw["declarations"]

        def query(**patch):
            return query_dependency_common_edges(data, **dict(kw, **patch))

        for field in ("organization", "environment", "build"):
            run = replace(b.inventory.execution, **{field: "other"})
            wrong = replace(b, inventory=replace(b.inventory, execution=run))
            self.assertEqual(dict(origin="synthetic", status="partial", reason="missing_declarations"),
                             query(declarations=[a, wrong]))
        for key in ("parent_grants", "dependency_grants", "inventory_grants", "declaration_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), query(**{key: set()}))
        for field in ("before", "after", "knownAt", "serviceSha256", "selectedRecurrence"):
            self.assertEqual("unverified_paths", query(paths_page=dict(kw["paths_page"], **{field: None}))["reason"])
