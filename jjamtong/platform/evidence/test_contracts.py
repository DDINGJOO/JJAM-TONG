"""Independent synthetic contract tests; these fixtures are not real executions."""
import copy
import json
import unittest

from jjamtong.tools.method_evidence.evidence import digest, method_key
from .contracts import (EvidenceReader, GraphRequest, GraphResult, SnapshotRef,
                        VersionMismatch, prepare)


def method(name, descriptor="()V"):
    return {"module": "board", "class": "fixture.Board", "name": name, "descriptor": descriptor}


def rehash(index):
    index["indexSha256"] = digest({k: v for k, v in index.items() if k != "indexSha256"})
    return index


def sample(run="run-a", build="build-a"):
    methods = [method(name) for name in ("entry", "validate", "query")]
    calls = [{"caller": methods[a], "target": methods[b], "kind": "possible-call"}
             for a, b in ((0, 1), (1, 2), (2, 1))]
    config = {"schema": "jjamtong.methods.v1", "adapter": "synthetic-test", "tools": {}}
    return rehash({"schema": "jjamtong.method-index.v1", "analysisRunId": run,
                   "buildIdentity": {"repository": "local:synthetic", "revision": "rev-a", "build": build,
                                     "module": "board", "artifactSha256": "a" * 64},
                   "config": config, "configSha256": digest(config), "methods": methods,
                   "input": {}, "provenance": {"adapterVersion": "synthetic-test"},
                   "staticEvidence": {name: {"version": "synthetic-1", "methods": copy.deepcopy(methods),
                                             "calls": copy.deepcopy(calls), "unresolved": [], "excluded": []}
                                      for name in ("javaparser", "wala")},
                   "limitations": ["Synthetic storage contract fixture, not verified Java analysis."],
                   "identityAssurance": "synthetic test only"})


def reference(index, tenant="team-a"):
    return SnapshotRef(tenant, index["analysisRunId"], index["indexSha256"])


def request(index, analyzer="wala", **budgets):
    return GraphRequest(reference(index), analyzer, ("board", "fixture.Board", "entry", "()V"), **budgets)


class ContractsTests(unittest.TestCase):
    @staticmethod
    def selected(index, methods, reasons=(), *, calls=(), missing=None, depth=4, **counts):
        class Source:
            def load(self, ref): return index
            def walk(self, query):
                coverage = dict(prepare(index)["wala"]["coverage"], **counts)
                coverage.pop(missing, None)
                return GraphResult(query, "PARTIAL" if reasons else "STATIC_CANDIDATES",
                                   methods, list(calls), list(reasons), coverage)

        return EvidenceReader(Source(), Source()).graph(request(index, max_depth=depth))

    def test_legacy_bodyless_declaration_requires_exact_flags_and_identity(self):
        index = sample()
        tool = index["staticEvidence"]["wala"]
        tool["calls"] = []
        tool["methods"][0].update(abstract=True, native=False, hasBody=False)
        tool["unresolved"] = [{"method": method("entry"), "reason": "no-body-declaration"}]
        before = copy.deepcopy(rehash(index))
        result = self.selected(index, [list(request(index).root)], ["ANALYZER_UNRESOLVED"])
        self.assertEqual(index, before)
        self.assertEqual(result.status, "STATIC_CANDIDATES")
        self.assertEqual(result.coverage["unresolved"], 1)
        self.assertEqual(result.diagnostics["normalDeclarations"], 1)
        self.assertEqual(result.diagnostics["items"][0]["kind"], "NORMAL_DECLARATION")
        self.assertEqual(result.diagnostics["selected"], 0)
        for flags in ({"native": True}, {"abstract": False}, {"hasBody": True}):
            other = copy.deepcopy(index)
            other["staticEvidence"]["wala"]["methods"][0].update(flags)
            result = self.selected(rehash(other), [list(request(index).root)], ["ANALYZER_UNRESOLVED"])
            self.assertEqual(result.status, "PARTIAL")
            self.assertEqual(result.diagnostics["normalDeclarations"], 0)
            self.assertEqual(result.diagnostics["items"][0]["kind"], "BODY_UNAVAILABLE")

    def test_scope_uses_full_symbol_and_unfinished_traversal_does_not_prove_outside(self):
        index = sample()
        tool = index["staticEvidence"]["wala"]
        tool["calls"] = []
        overload = method("entry", "(I)V")
        index["methods"].append(overload)
        tool["methods"].append(overload)
        tool["unresolved"] = [{"caller": overload, "reason": "call-resolution-failed"}]
        nodes = [list(request(index).root)]
        result = self.selected(rehash(index), nodes, ["ANALYZER_UNRESOLVED"])
        self.assertEqual(result.status, "STATIC_CANDIDATES")
        self.assertEqual(result.diagnostics["outside"], 1)
        for limit in ("DEPTH_LIMIT", "NODE_LIMIT", "EDGE_LIMIT", "TIME_BUDGET"):
            result = self.selected(index, nodes, [limit, "ANALYZER_UNRESOLVED"])
            self.assertEqual(result.status, "PARTIAL")
            self.assertIn(limit, result.reasons)
            self.assertEqual(result.diagnostics["unknown"], 1)
        tool["unresolved"].extend([
            {"caller": dict(method("entry"), module="foreign"), "reason": "SECRET"},
            {"source": "Secret.java", "line": 2, "reason": "declaration-resolution-failed",
             "failureType": "SECRET"},
            {"target": method("entry"), "reason": "reflection-target-not-inferred"},
        ])
        result = self.selected(rehash(index), nodes, ["ANALYZER_UNRESOLVED"])
        self.assertEqual(result.status, "PARTIAL")
        self.assertEqual(result.diagnostics["unknown"], 3)
        self.assertEqual(result.diagnostics["selected"], 0)
        self.assertNotIn("SECRET", json.dumps(result.diagnostics))
        self.assertNotIn("Secret.java", json.dumps(result.diagnostics))

    def test_bounded_detail_prioritizes_selected_and_preserves_full_counts(self):
        index = sample()
        tool = index["staticEvidence"]["wala"]
        tool["calls"] = []
        tool["unresolved"] = [{"caller": method("validate"), "reason": "call-resolution-failed"}] * 30
        tool["unresolved"].append({"caller": method("entry"), "reason": "method-reference-not-expanded"})
        tool["excluded"] = [{"caller": method("entry"), "target": method("outside"),
                             "reason": "outside-include-package-call"}]
        tool["calls"].append({"caller": method("entry"), "target": method("gone"), "kind": "declared-call"})
        result = self.selected(rehash(index), [list(request(index).root)])
        detail = result.diagnostics
        self.assertEqual(result.status, "PARTIAL")
        self.assertEqual(detail["selected"], 3)
        self.assertEqual(detail["outside"], 30)
        self.assertTrue(detail["truncated"])
        self.assertEqual(len(detail["items"]), 20)
        self.assertEqual([item["kind"] for item in detail["items"][:3]],
                         ["UNSUPPORTED", "EXCLUDED", "DANGLING_CALL"])

    def test_unreported_diagnostics_are_not_an_empty_observation(self):
        index = sample()
        del index["staticEvidence"]["wala"]["excluded"]
        result = self.selected(rehash(index), [list(request(index).root)])
        self.assertEqual(result.status, "PARTIAL")
        self.assertIn("DIAGNOSTICS_NOT_COLLECTED", result.reasons)

    def test_only_complete_projection_can_establish_outside_diagnostics(self):
        index = sample()
        tool = index["staticEvidence"]["wala"]
        tool["unresolved"] = [{"caller": method("query"), "reason": "call-resolution-failed"}]
        calls = tool["calls"]
        nodes = [list(method_key(m)) for m in tool["methods"]]
        reasons = ["ANALYZER_UNRESOLVED"]
        for methods, edges in ((nodes[:1], []), (nodes[:2], calls[:1]),
                               (nodes, calls[:-1]), (nodes, [calls[0], calls[1], calls[1]])):
            result = self.selected(rehash(index), methods, reasons, calls=edges)
            self.assertIn("GRAPH_INCOMPLETE", result.reasons)
            self.assertEqual(result.status, "PARTIAL")
            self.assertEqual(result.diagnostics["outside"], 0)
            self.assertEqual(result.diagnostics["unknown"], int(len(methods) < 3))
        result = self.selected(index, nodes, reasons, calls=reversed(calls))
        self.assertEqual(result.reasons, reasons)
        self.assertEqual(result.diagnostics["selected"], 1)

        # At depth two the only remaining edge returns to an already visited node.
        self.assertEqual(self.selected(index, nodes, reasons, calls=calls[:2], depth=2).reasons, reasons)
        self.assertIn("GRAPH_INCOMPLETE", self.selected(index, nodes, reasons, calls=calls[:1], depth=1).reasons)

        tool["calls"] = []
        result = self.selected(rehash(index), nodes, reasons)
        self.assertIn("GRAPH_INCOMPLETE", result.reasons)
        stale = self.selected(index, nodes[:1], reasons, analyzerVersion="other")
        self.assertIn("GRAPH_INCOMPLETE", stale.reasons)
        self.assertEqual(stale.diagnostics["unknown"], 1)
        for field in ("unresolved", "excluded", "danglingCalls", "inputCalls", "indexedCalls", "inventoryMethods"):
            with self.subTest(field=field):
                result = self.selected(index, nodes[:1], reasons, missing=field)
                self.assertIn("DIAGNOSTIC_COUNT_MISMATCH", result.reasons)
                self.assertEqual(result.status, "PARTIAL")
                self.assertEqual(result.diagnostics["unknown"], 1)
        self.assertEqual(self.selected(index, nodes[:1], reasons).status, "STATIC_CANDIDATES")

    def test_inconsistent_aggregate_prevents_outside_classification(self):
        index = sample()
        tool = index["staticEvidence"]["wala"]
        tool["unresolved"] = [{"caller": method("entry"), "reason": "call-resolution-failed"},
                              {"caller": method("query"), "reason": "constructor-resolution-failed"}]
        tool["calls"] = [{"caller": method("validate"), "target": method("gone"), "kind": "declared-call"}]
        nodes = [list(request(rehash(index)).root)]
        self.assertEqual(self.selected(index, nodes).diagnostics["outside"], 2)
        for counts in ({"unresolved": 3}, {"excluded": 1}, {"danglingCalls": 0}):
            with self.subTest(counts=counts):
                result = self.selected(index, nodes, **counts)
                self.assertIn("DIAGNOSTIC_COUNT_MISMATCH", result.reasons)
                self.assertEqual(result.status, "PARTIAL")
                self.assertEqual(result.diagnostics["selected"], 1)
                self.assertEqual(result.diagnostics["outside"], 0)
                self.assertEqual(result.diagnostics["unknown"], 2)
                self.assertEqual([row["scope"] for row in result.diagnostics["items"]],
                                 ["selected", "unknown", "unknown"])

    def test_incomplete_graph_or_conflicting_diagnostic_evidence_never_means_success(self):
        index = sample()
        nodes = [list(request(index).root)]
        for selected, reasons, expected in (([], [], "GRAPH_INCOMPLETE"),
                                             (nodes, ["ANALYZER_UNRESOLVED"], "DIAGNOSTIC_COUNT_MISMATCH")):
            result = self.selected(index, selected, reasons)
            self.assertEqual(result.status, "PARTIAL")
            self.assertIn(expected, result.reasons)
        tool = index["staticEvidence"]["wala"]
        tool["methods"].append(dict(method("entry"), abstract=True, native=False, hasBody=False))
        tool["unresolved"] = [{"method": method("entry"), "reason": "no-body-declaration"},
                              {"caller": method("entry"), "method": method("query"),
                               "target": dict(method("hidden"), module="foreign"),
                               "reason": "call-resolution-failed"}]
        result = self.selected(rehash(index), nodes)
        self.assertEqual(result.status, "PARTIAL")
        self.assertEqual(result.diagnostics["unknown"], 2)
        self.assertEqual(result.diagnostics["normalDeclarations"], 0)
        self.assertNotIn("foreign", json.dumps(result.diagnostics))

    def test_exact_reference_and_budgets_are_mandatory(self):
        for tenant, run, sha in (("../a", "run-a", "a" * 64), ("a", "", "a" * 64), ("a", "r", "latest")):
            with self.assertRaises(ValueError):
                SnapshotRef(tenant, run, sha)
        for kwargs in ({"max_depth": 13}, {"max_nodes": 0}, {"max_edges": True}):
            with self.assertRaises(ValueError):
                request(sample(), **kwargs)
        with self.assertRaises(ValueError):
            request(sample(), "combined")

    def test_digest_mutation_and_inventory_mismatch_rejected(self):
        index = sample()
        index["buildIdentity"]["build"] = "changed"
        with self.assertRaises(ValueError):
            prepare(index)
        index = sample()
        index["methods"].append(method("invented"))
        with self.assertRaisesRegex(ValueError, "inventories"):
            prepare(rehash(index))

    def test_module_and_missing_analyzer_version_rejected(self):
        for field, value in (("version", ""), ("methods", [dict(method("entry"), module="wrong")])):
            index = sample()
            index["staticEvidence"]["wala"][field] = value
            with self.assertRaises(ValueError):
                prepare(rehash(index))

    def test_dangling_calls_counted_without_inventing_nodes(self):
        index = sample()
        index["staticEvidence"]["wala"]["calls"].append(
            {"caller": method("entry"), "target": method("generated-unknown"), "kind": "possible-call"})
        derived = prepare(rehash(index))
        self.assertEqual(1, derived["wala"]["coverage"]["danglingCalls"])
        self.assertEqual(3, len(derived["wala"]["nodes"]))
        self.assertEqual(3, len(derived["wala"]["edges"]))
        self.assertEqual(0, derived["javaparser"]["coverage"]["danglingCalls"])

    def test_unknown_payload_fields_are_rejected_at_every_import_level(self):
        for place in ("top", "call", "method", "input", "provenance", "unresolved"):
            index = sample()
            targets = {"top": index, "call": index["staticEvidence"]["wala"]["calls"][0],
                       "method": index["methods"][0], "input": index["input"],
                       "provenance": index["provenance"]}
            if place == "unresolved":
                index["staticEvidence"]["wala"]["unresolved"] = [{"reason": "reflection", "token": "SECRET"}]
            else:
                targets[place]["token"] = "SECRET"
            with self.subTest(place=place), self.assertRaises(ValueError):
                prepare(rehash(index))

    def test_relative_java_source_paths_are_preserved(self):
        for source in (
            "fixture/Board.java",
            "generated sources/fixture/Board.java",
            "modules/catalog sync/nested test fixtures/Catalog Entries.java",
        ):
            with self.subTest(source=source):
                index = sample()
                java = index["staticEvidence"]["javaparser"]
                java["methods"][0].update(source=source, line=4)
                java["calls"][0].update(source=source, line=6, kind="declared-call")

                projected = prepare(rehash(index))["javaparser"]

                self.assertEqual(3, projected["coverage"]["inventoryMethods"])
                self.assertEqual(source, projected["edges"][0][3]["source"])

    def test_java_source_locations_reject_invalid_paths(self):
        for source in (
            "/generated sources/Board.java",
            "C:/generated sources/Board.java",
            "generated sources/../Board.java",
            "generated\tsources/Board.java",
            "generated\nsources/Board.java",
            "generated\0sources/Board.java",
            "generated sources/Board.txt",
            "class Board { void run() {} } // Board.java",
        ):
            for field in ("methods", "calls"):
                with self.subTest(source=source, field=field), self.assertRaises(ValueError):
                    index = sample()
                    index["staticEvidence"]["javaparser"][field][0]["source"] = source
                    prepare(rehash(index))

    def test_malformed_containers_fail_with_validation_errors(self):
        for field, value in (("staticEvidence", None), ("methods", {}), ("config", []),
                             ("limitations", "wrong"), ("buildIdentity", "wrong")):
            index = sample()
            index[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                prepare(rehash(index))
        index = sample()
        index["staticEvidence"]["wala"]["calls"] = "wrong"
        with self.assertRaises(ValueError):
            prepare(rehash(index))

    def test_missing_history_never_queries_another_graph(self):
        class Missing:
            def load(self, ref): return None
            def walk(self, query): raise AssertionError("Graph must not be called")
        reader = EvidenceReader(Missing(), Missing())
        self.assertEqual(["HISTORY_NOT_COLLECTED"], reader.graph(request(sample())).reasons)
        self.assertEqual("HISTORY_NOT_COLLECTED", reader.trace(reference(sample()),
                         {"spans": [], "collectionReasons": []}, "1" * 32, "c" * 64)["reason"])

    def test_replaceable_graph_port_checks_exact_projection_stamp(self):
        index = sample()
        class Source:
            def load(self, ref): return index
        class OtherEngine:
            def walk(self, query):
                stale = request(sample("run-b"))
                return GraphResult(stale, "STATIC_CANDIDATES", [], [], [], {})
        with self.assertRaises(VersionMismatch):
            EvidenceReader(Source(), OtherEngine()).graph(request(index))

    def test_consumer_rejects_wrong_repository_snapshot(self):
        class WrongSource:
            def load(self, ref): return sample("other")
        with self.assertRaises(VersionMismatch):
            EvidenceReader(WrongSource(), None).trace(reference(sample()), {}, "1" * 32, "c" * 64)


if __name__ == "__main__":
    unittest.main()
