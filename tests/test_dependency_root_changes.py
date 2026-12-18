from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_dependency_component_paths import component_paths_sample
from jjamtong.tools.evidence_web.flow_join import query_dependency_component_paths, query_dependency_root_changes


def root_changes_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_component_delta": evidence["componentDependencyComponentDelta"]})
    data, kw = component_paths_sample(previous)
    paths = (query_dependency_component_paths(data, **kw) if evidence is None else
             evidence["parallel"]["pm_core_dependency_component_paths"]["synthetic"])
    return data, dict(kw, paths_page=paths)


def root_changes_results(evidence):
    data, kw = root_changes_sample(evidence)
    a, b = kw["declarations"]

    def query(**patch):
        return query_dependency_root_changes(data, **dict(kw, **patch))

    return dict(actual=query_dependency_root_changes(data), synthetic=query(),
                missing=query(declarations=[a]), late=query(declarations=[a, replace(b, known_at=13)]),
                gap=query(declarations=[a, replace(b, edges=b.edges[:2])]),
                conflict=query(declarations=[a, b, replace(a, edges=())]),
                restricted=query(declaration_grants=set()), mismatch=query(paths_page={}))


def digest(value):
    return sha256(value.encode()).hexdigest()


class RootChangesTest(unittest.TestCase):
    def test_grouping_and_sources(self):
        result = root_changes_results(None)
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["synthetic"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["execution"], page["causation"]))
        rows = {r["namespaceSha256"]: r for r in page["roots"]}
        direct, old, shared, new = [rows[digest("org."+s)] for s in "abcd"]
        self.assertEqual("before_only", old["observation"])
        self.assertEqual("after_only", new["observation"])
        self.assertFalse(direct["changed"])
        self.assertTrue(shared["changed"])
        for side, version, source, other in (("before", "2", "left", old), ("after", "3", "right", new)):
            self.assertTrue(page[side]["cycleDetected"])
            self.assertEqual(digest("graph-"+source), page[side]["declarations"][0]["sourceSha256"])
            self.assertEqual("direct", direct[side][0]["kind"])
            self.assertEqual(digest("5"), shared[side][0]["rootVersionSha256"])
            for root in (shared, other):
                self.assertEqual(digest(version), root[side][0]["reachedVersionSha256"])
                self.assertEqual(1, root[side][0]["pathCount"])
        for case, status in (("gap", "partial"), ("missing", "partial"), ("late", "partial"),
                             ("conflict", "conflict"), ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, result[case]["status"])
            self.assertNotIn("roots", result[case])
            self.assertNotIn("before", result[case])

    def test_replay_and_parallel_routes(self):
        data, kw = root_changes_sample()
        a, b = kw["declarations"]

        def query(**patch):
            return query_dependency_root_changes(data, **dict(kw, **patch))

        for field in ("organization", "environment", "build"):
            other = replace(b.inventory.execution, **{field: "other"})
            wrong = replace(b, inventory=replace(b.inventory, execution=other))
            self.assertEqual("missing_declarations", query(declarations=[a, wrong])["reason"])
        for field in ("dependency_grants", "inventory_grants", "declaration_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{field: set()}))
        page = kw.pop("paths_page")
        for field in ("before", "after", "selectedComponent"):
            self.assertEqual("unverified_paths", query(paths_page=dict(page, **{field: {}}))["reason"])
        shared, middle, changed, other = b.inventory.components
        graph = replace(b, edges=((None, shared), (None, middle), (middle, changed),
                                  (middle, other), (other, changed)))
        kw["declarations"] = [a, graph]
        replay = query_dependency_component_paths(data, **kw)
        roots = query(paths_page=replay)["roots"]
        row = next(r for r in roots if r["namespaceSha256"] == digest("org.c"))
        self.assertEqual(2, row["after"][0]["pathCount"])
