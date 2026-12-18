from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_recurrence_dependency_change import dependency_sample
from jjamtong.tools.evidence_web.flow_join import (
    DependencyInventory, query_dependency_component_delta, query_recurrence_dependency_change,
)


def component_delta_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_shared_service_recurrence": evidence["componentSharedServiceRecurrence"]})
    data, kw = dependency_sample(previous)
    page = (query_recurrence_dependency_change(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_recurrence_dependency_change"]["synthetic"])
    group = next(row for row in page["services"] if row["observation"] == "both")
    old, new = (edge.target for edge in kw["direct_calls"][:2])
    shared = (("org.a", "lib", "1"), ("org.c", "common", "5"))
    left = DependencyInventory(old, "left", 8, shared + (("org.a", "lib", "2"), ("org.b", "lib", "1")), True)
    right = DependencyInventory(new, "right", 12, shared + (("org.a", "lib", "3"), ("org.d", "lib", "1")), True)
    return data, dict(kw, dependency_page=page, service_sha256=group["serviceSha256"],
                      before_call=group["before"][0], after_call=group["after"][0],
                      inventories=[left, right], inventory_grants={old, new})


def component_delta_results(evidence):
    data, kw = component_delta_sample(evidence)
    a, b = kw["inventories"]

    def query(**patch):
        return query_dependency_component_delta(data, **dict(kw, **patch))

    return dict(actual=query_dependency_component_delta(data), synthetic=query(),
                empty=query(inventories=[replace(x, components=()) for x in (a, b)]),
                gap=query(inventories=[a, replace(b, complete=False)]), missing=query(inventories=[a]),
                late=query(inventories=[a, replace(b, known_at=13)]),
                conflict=query(inventories=[a, b, replace(a, components=())]),
                restricted=query(inventory_grants={a.execution}), mismatch=query(before_call=kw["after_call"]))


class ComponentDeltaTest(unittest.TestCase):
    def test_sets_and_sources(self):
        result = component_delta_results(None)
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["synthetic"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["execution"], page["causation"]))
        digest = lambda value: sha256(value.encode()).hexdigest()
        rows = {r["namespaceSha256"]: r for r in page["components"]}
        for suffix, expected in zip("abcd", ("version_changed", "removed", "unchanged", "added")):
            self.assertEqual(expected, rows[digest("org."+suffix)]["change"])
        for side, versions, source in (("before", "12", "left"), ("after", "13", "right")):
            self.assertEqual(sorted(map(digest, versions)), rows[digest("org.a")][side+"VersionsSha256"])
            self.assertEqual(digest(source), page["inventories"][side][0]["sourceSha256"])
        self.assertEqual("empty", result["empty"]["status"])
        for case, status in (("gap", "partial"), ("missing", "partial"), ("late", "partial"),
                             ("conflict", "conflict"), ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, result[case]["status"])
            self.assertNotIn("components", result[case])
            self.assertNotIn("beforeCall", result[case])

    def test_binding_and_order(self):
        data, kw = component_delta_sample()
        a, b = kw["inventories"]

        def query(**patch):
            return query_dependency_component_delta(data, **dict(kw, **patch))

        self.assertEqual(query(), query(inventories=[b, a, replace(a, components=a.components[::-1])]))
        for field in ("organization", "environment", "build"):
            other = replace(b, execution=replace(b.execution, **{field: "other"}))
            self.assertEqual("missing_inventory", query(inventories=[a, other])["reason"])
        for field in ("dependency_grants", "parent_grants", "inventory_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{field: set()}))
        for patch in ({"service_sha256": "0"*64}, {"dependency_page": {}}, {"after_call": kw["before_call"]}):
            self.assertEqual("unverified_dependency_pair", query(**patch)["reason"])
