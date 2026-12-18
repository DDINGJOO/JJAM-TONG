from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from tests.test_cut_retry_execution_paths import digest, path_inputs, unchanged_build_inputs
from jjamtong.tools.evidence_web.flow_join import (
    DependencyInventory, query_cut_retry_component_versions, query_cut_retry_execution_paths,
)


def version_inputs(evidence=None, same=False):
    if same:
        with patch("tests.test_cut_successor_owners.successor_inputs", unchanged_build_inputs):
            data, kw = path_inputs()
    else:
        previous = None if evidence is None else dict(evidence, parallel={
            "pm_core_cut_interval_retry_lineage": evidence["componentDependencyCutIntervalRetryLineage"]})
        data, kw = path_inputs(previous)
    page = (query_cut_retry_execution_paths(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_retry_execution_paths"]["sameBuild" if same else "converging"])
    package = ("demo.labs", "broker")
    rows = [DependencyInventory(endpoint.execution, source, t,
                                ((*package, version), ("other", "broker", "9")), True)
            for endpoint, source, t, version in zip(kw["retry_pair"], ("archive", "manifest"),
                                                    (14, 15), ("1", "1" if same else "2"))]
    return data, dict(kw, execution_paths_page=page, retry_inventories=rows, retry_package=package,
                      retry_inventory_grants={row.execution for row in rows})


def sample(evidence=None):
    data, kw = version_inputs(evidence)
    a, b = kw["retry_inventories"]
    other, args = version_inputs(evidence, same=True)

    def query(**patches):
        return query_cut_retry_component_versions(data, **dict(kw, **patches))

    return dict(actual=query_cut_retry_component_versions(data), converging=query(),
                sameBuild=query_cut_retry_component_versions(other, **args),
                unchanged=query(retry_package=("other", "broker")),
                absent=query(retry_package=("demo.labs", "absent")),
                conflict=query(retry_inventories=[a, b, replace(b, components=())]),
                gap=query(retry_inventories=[a, replace(b, complete=False)]),
                late=query(retry_inventories=[a, replace(b, known_at=16)]),
                mismatch=query(execution_paths_page={}), restricted=query(retry_inventory_grants=set()))


class RetryVersionTest(unittest.TestCase):
    def test_versions(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        for key, changed, change in (("converging", True, "version_changed"), ("unchanged", True, "unchanged"),
                                     ("sameBuild", False, "unchanged"), ("absent", True, "absent")):
            row = result[key]
            self.assertEqual(("complete", changed, True, change, "unknown", "unknown", "unknown"),
                             tuple(row[k] for k in ("status", "buildChanged", "assetChanged", "change",
                                                   "execution", "causation", "recovery")))
        self.assertFalse(result["absent"]["prior"]["included"])
        self.assertEqual([digest("9")], result["unchanged"]["following"]["versionsSha256"])
        row = result["converging"]
        self.assertEqual(digest("demo.labs"), row["namespaceSha256"])
        self.assertEqual(digest("broker"), row["nameSha256"])
        for side, version, source, known in (("prior", "1", "archive", 14), ("following", "2", "manifest", 15)):
            self.assertEqual([digest(version)], row[side]["versionsSha256"])
            self.assertEqual([dict(sourceSha256=digest(source), knownAt=known)], row[side]["inventories"])
        self.assertEqual("restricted", result["restricted"]["status"])
        for key, reason in (("conflict", "conflicting_inventory"), ("gap", "inventory_gap"),
                            ("late", "late_inventory"), ("mismatch", "unverified_execution_paths")):
            self.assertEqual(reason, result[key]["reason"])
            self.assertNotIn("prior", result[key])

    def test_scope_and_proof(self):
        data, kw = version_inputs()
        a, b = kw["retry_inventories"]

        def query(**patches):
            return query_cut_retry_component_versions(data, **dict(kw, **patches))

        page = kw["execution_paths_page"]
        self.assertEqual(digest(json.dumps(page, sort_keys=True)), query()["executionPathsSha256"])
        for field in ("organization", "environment", "deployment"):
            foreign = replace(b, execution=replace(b.execution, **{field: "elsewhere"}))
            self.assertEqual("missing_inventory", query(retry_inventories=[a, foreign])["reason"])
        for grant in ("retry_execution_grants", "inventory_grants", "retry_inventory_grants"):
            self.assertEqual("restricted", query(**{grant: set()})["status"])
        self.assertEqual("removed", query(retry_inventories=[replace(b, components=()), a])["change"])
        self.assertEqual("added", query(retry_inventories=[replace(a, components=()), b])["change"])
        data, kw = version_inputs(same=True)
        a, b = kw["retry_inventories"]
        self.assertEqual("conflict", query(retry_inventories=[a, replace(b, components=())])["status"])
