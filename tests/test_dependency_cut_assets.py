from dataclasses import replace
import unittest

from tests.test_dependency_common_edges import common_edges_sample, digest, version
from jjamtong.tools.evidence_web.flow_join import (
    query_dependency_common_edges, query_dependency_component_paths, query_dependency_cut_assets,
)


def cut_sample(evidence=None):
    data, kw = common_edges_sample(evidence)
    a, b = kw["declarations"]
    shared, middle, changed, other = b.inventory.components
    merged = replace(b, edges=((None, shared), (None, middle), (None, other),
                               (other, middle), (middle, changed), (middle, shared)))
    kw.pop("paths_page")
    kw["declarations"] = [a, merged]
    kw["paths_page"] = query_dependency_component_paths(data, **kw)
    page = (query_dependency_common_edges(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_dependency_common_edges"]["converging"])
    edge, = version(page, "after", "3")["commonEdges"]
    return data, dict(kw, common_page=page, selected_side="after", reached_version_sha256=digest("3"),
                      selected_cut=edge)


def cut_assets_results(evidence):
    data, kw = cut_sample(evidence)
    a, b = kw["declarations"]
    edge = kw["selected_cut"]

    def query(**patch):
        return query_dependency_cut_assets(data, **dict(kw, **patch))

    nodes = b.inventory.components
    dense = replace(b, edges=tuple((x, y) for x in (None,) + nodes for y in nodes))
    result = dict(actual=query_dependency_cut_assets(data), converging=query(),
                  reversed=query(selected_cut=dict(parent=edge["child"], child=edge["parent"])),
                  conflict=query(declarations=[a, b, replace(a, edges=())]),
                  missing=query(declarations=[a]), late=query(declarations=[a, replace(b, known_at=13)]),
                  limit=query(declarations=[a, dense]), mismatch=query(common_page={}),
                  restricted=query(dependency_grants=set()))
    data, original = common_edges_sample(evidence)
    common = (query_dependency_common_edges(data, **original) if evidence is None else
              evidence["parallel"]["pm_core_dependency_common_edges"]["synthetic"])
    result["noCut"] = query(**original, common_page=common)
    return result


class CutAssetsTest(unittest.TestCase):
    def test_direction_and_deployment(self):
        results = cut_assets_results(None)
        page = results["converging"]
        self.assertEqual("missing_scope", results["actual"]["reason"])
        self.assertEqual("required", version(page, "after", "3")["status"])
        self.assertEqual(2, version(page, "after", "3")["through"])
        self.assertEqual("not_traversed", version(page, "before", "2")["status"])
        self.assertEqual("not_traversed", version(page, "after", "1")["status"])
        self.assertEqual({"reachedVersionSha256": digest("3"), "status": "not_observed"},
                         version(page, "before", "3"))
        for side, zone in (("before", "blue"), ("after", "green")):
            call = page[side]["call"]
            self.assertEqual(digest(zone), call["deploymentSha256"])
            self.assertEqual(digest("registry-"+zone), call["assetSourceSha256"])
            self.assertEqual(digest("probe-"+zone), call["linkSourceSha256"])
        for key in ("execution", "causation", "runtimeImpact"):
            self.assertEqual("unknown", page[key])
        for case, reason in (("reversed", "unverified_cut"), ("noCut", "unverified_cut"),
                             ("missing", "missing_declarations"), ("limit", "path_limit"),
                             ("late", "late_declarations"), ("conflict", "conflicting_declarations"),
                             ("mismatch", "unverified_common_edges")):
            self.assertEqual(reason, results[case]["reason"])
            self.assertFalse({"before", "after", "selectedCut"} & results[case].keys())
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_same_cut_different_root_coverage(self):
        data, kw = common_edges_sample()
        a, b = kw["declarations"]
        shared, middle, changed, other = a.inventory.components
        kw["declarations"] = [replace(a, edges=((None, middle), (middle, shared),
                                                 (middle, changed))), replace(b, edges=b.edges+((middle, shared),))]
        kw.pop("paths_page")
        kw["paths_page"] = query_dependency_component_paths(data, **kw)
        page = query_dependency_common_edges(data, **kw)
        edge, = version(page, "before", "1")["commonEdges"]
        result = query_dependency_cut_assets(data, **kw, common_page=page, selected_side="before",
                                              reached_version_sha256=digest("1"), selected_cut=edge)
        self.assertEqual("required", version(result, "before", "1")["status"])
        row = version(result, "after", "1")
        self.assertEqual(("partial_bypass", "direct", 2, 1),
                         (row["status"], row["declarationStatus"], row["through"], row["bypass"]))

    def test_selection_and_scope(self):
        data, kw = cut_sample()
        a, b = kw["declarations"]

        def query(**patch):
            return query_dependency_cut_assets(data, **dict(kw, **patch))

        for field in ("organization", "environment", "build"):
            run = replace(b.inventory.execution, **{field: "other"})
            wrong = replace(b, inventory=replace(b.inventory, execution=run))
            self.assertEqual(dict(origin="synthetic", status="partial", reason="missing_declarations"),
                             query(declarations=[a, wrong]))
        for field in ("parent_grants", "declaration_grants", "inventory_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), query(**{field: set()}))
        for patch in (dict(selected_side="before"), dict(reached_version_sha256=digest("1")),
                      dict(selected_cut=None)):
            self.assertEqual("unverified_cut", query(**patch)["reason"])
        self.assertEqual("unverified_paths", query(paths_page={})["reason"])
