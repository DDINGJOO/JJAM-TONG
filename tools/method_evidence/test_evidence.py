"""Independent boundary tests: incorrect identity must never become execution evidence."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from . import evidence
from .evidence import (build_identity, create_index, digest, file_digest, load_index,
                       query as actual_query, read_otlp, save_index, source_digest)


def query(index, collection, trace_id, config="c" * 64, **kwargs):
    return actual_query(index, collection, trace_id, config, **kwargs)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sources = self.root / "sources"
        self.sources.mkdir()
        (self.sources / "Board.java").write_text("class Board { void find() {} }\n")
        self.artifact = self.root / "board.jar"
        self.artifact.write_bytes(b"synthetic build bytes, not a JVM execution fixture")
        self.identity = {"repository": "local:test", "revision": "rev-A", "build": "build-A", "module": "board",
                         "artifactSha256": file_digest(self.artifact)}
        self.manifest = dict(self.identity, sourceState="clean", sourceFiles=[
            {"path": "Board.java", "sha256": file_digest(self.sources / "Board.java")}])
        self.method = {"module": "board", "class": "fixture.Board", "name": "find", "descriptor": "()V"}
        self.analysis = {"schema": "jjamtong.methods.v1", "module": "board", "metadata": self.identity,
                         "input": {"artifactSha256": self.identity["artifactSha256"],
                                   "sourceTreeSha256": source_digest(self.sources)},
                         "scope": {"includePackage": "fixture"}, "provenance": {"adapterVersion": "test-1"},
                         "tools": {"javaparser": {"version": "test-1", "methods": [self.method], "calls": []},
                                   "wala": {"version": "test-2", "methods": [self.method], "calls": []}}, "limitations": []}
        self.index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "run-A")
        self.trace = "1" * 32
        self.span = {"traceId": self.trace, "spanId": "2" * 16, "parentSpanId": None,
                     "resource": dict(self.identity, configSha256="c" * 64), "class": "fixture.Board", "method": "find", "links": [],
                     "startTimeUnixNano": "1", "endTimeUnixNano": "2", "error": False}

    def collection(self, *spans):
        return {"spans": list(spans), "collectionReasons": []}

    def test_exact_identity_unique_descriptor_is_derived(self):
        result = query(self.index, self.collection(self.span), self.trace)
        self.assertEqual("OBSERVED", result["status"])
        self.assertEqual("unique-name-resolved", result["spans"][0]["symbolStatus"])
        self.assertIn("derived", result["spans"][0]["symbolReason"])

    def test_each_build_field_rejects_a_false_join(self):
        for field in self.identity:
            span = copy.deepcopy(self.span)
            span["resource"][field] = "f" * 64 if field == "artifactSha256" else "wrong"
            result = query(self.index, self.collection(span), self.trace)
            self.assertEqual("MISMATCH", result["status"], field)
            self.assertFalse(result["spans"])

    def test_missing_build_or_config_stays_unresolved(self):
        span = copy.deepcopy(self.span)
        del span["resource"]["revision"]
        self.assertEqual("UNRESOLVED", query(self.index, self.collection(span), self.trace)["status"])
        self.assertEqual("UNRESOLVED", query(self.index, self.collection(self.span), self.trace, "d" * 64)["status"])
        self.assertEqual("MISSING_TELEMETRY_CONFIG", actual_query(self.index, self.collection(self.span), self.trace)["reason"])

    def test_overload_does_not_pick_a_descriptor(self):
        self.analysis["tools"]["javaparser"]["methods"].append(dict(self.method, descriptor="(I)V"))
        index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "run-overload")
        record = query(index, self.collection(self.span), self.trace)["spans"][0]
        self.assertEqual("UNRESOLVED_CODE_SYMBOL", record["symbolStatus"])
        self.assertEqual(2, len(record["symbolCandidates"]))

    def trace_candidates(self, index, analyzer="wala"):
        return evidence.method_trace_candidates(
            index, self.collection(self.span), analyzer, evidence.method_key(self.method), "c" * 64, 10, 0)

    def test_trace_candidates_keep_duplicate_combined_symbols_ambiguous_like_detail(self):
        for second in (self.method, dict(self.method, descriptor="(D)V")):
            with self.subTest(second=second):
                index = copy.deepcopy(self.index)
                index["methods"].append(second)
                del index["indexSha256"]
                index["indexSha256"] = digest(index)
                detail = query(index, self.collection(self.span), self.trace)["spans"][0]
                self.assertEqual("UNRESOLVED_CODE_SYMBOL", detail["symbolStatus"])
                self.assertEqual(2, len(detail["symbolCandidates"]))
                page = self.trace_candidates(index)
                self.assertEqual(("UNRESOLVED", ["AMBIGUOUS_CODE_SYMBOL"], [], False),
                                 (page["status"], page["reasons"], page["traces"], page["hasMore"]))

    def test_trace_candidates_require_one_declaration_in_selected_analyzer(self):
        self.analysis["tools"]["wala"]["methods"].append(dict(self.method, line=41))
        index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "repeated")
        self.assertEqual([self.method], index["methods"])
        page = self.trace_candidates(index)
        self.assertEqual(("UNRESOLVED", ["AMBIGUOUS_CODE_SYMBOL"], []),
                         (page["status"], page["reasons"], page["traces"]))
        page = self.trace_candidates(index, "javaparser")
        self.assertEqual("MATCHED", page["status"])
        self.assertEqual([{"traceId": self.trace, "matchingSpanRecords": 1}], page["traces"])

    def test_trace_candidates_incomplete_inventories_cannot_prove_uniqueness(self):
        incomplete = {k: v for k, v in self.method.items() if k != "descriptor"}
        for source in ("wala", "combined"):
            for methods in (None, [], {}, [incomplete, self.method], [self.method, None]):
                with self.subTest(source=source, methods=methods):
                    index = copy.deepcopy(self.index)
                    tool = index if source == "combined" else index["staticEvidence"][source]
                    if methods is None:
                        del tool["methods"]
                    else:
                        tool["methods"] = methods
                    page = self.trace_candidates(index)
                    self.assertEqual(("UNRESOLVED", ["METHOD_NOT_INDEXED"], []),
                                     (page["status"], page["reasons"], page["traces"]))

    def test_history_is_immutable_and_explicit(self):
        save_index(self.index, self.root / "history")
        with self.assertRaises(FileExistsError):
            save_index(self.index, self.root / "history")
        self.assertEqual(self.index, load_index(self.root / "history", "run-A"))
        self.assertEqual("HISTORY_NOT_COLLECTED", query(load_index(self.root, "missing"),
                                                      self.collection(self.span), self.trace)["reason"])
        with self.assertRaises(ValueError):
            load_index(self.root, "../run-A")

    def test_compact_history_bytes_keep_semantics_and_boundary_controls(self):
        history = self.root / "compact-history"
        destination = save_index(self.index, history)
        raw = destination.read_bytes()
        expected = json.dumps(self.index, ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(expected, raw)
        self.assertEqual(self.index, json.loads(raw))
        self.assertNotIn(b"\n", raw)
        original = evidence.MAX_BYTES
        try:
            evidence.MAX_BYTES = len(raw)
            self.assertEqual(raw, save_index(self.index, self.root / "exact-history").read_bytes())
            evidence.MAX_BYTES = len(raw) - 1
            with self.assertRaisesRegex(ValueError, "10 MiB"):
                save_index(self.index, self.root / "rejected-history")
            self.assertFalse((self.root / "rejected-history" / "run-A.json").exists())
            self.assertFalse(list((self.root / "rejected-history").glob(".index-*")))
            with self.assertRaises(ValueError):
                save_index(self.index, history)
            self.assertEqual(raw, destination.read_bytes())
        finally:
            evidence.MAX_BYTES = original

    def test_existing_pretty_raw_and_saved_index_remain_readable(self):
        raw = json.loads(json.dumps(self.analysis, ensure_ascii=False, indent=2))
        self.assertEqual(self.index, create_index(raw, self.manifest, self.artifact, self.sources, "run-A"))
        history = self.root / "legacy-history"
        history.mkdir()
        (history / "run-A.json").write_text(json.dumps(self.index, ensure_ascii=False, indent=2) + "\n")
        self.assertEqual(self.index, load_index(history, "run-A"))

    def test_actual_bytes_and_source_must_match(self):
        self.artifact.write_bytes(b"different artifact")
        with self.assertRaisesRegex(ValueError, "Artifact"):
            create_index(self.analysis, self.manifest, self.artifact, self.sources, "bad")
        self.artifact.write_bytes(b"synthetic build bytes, not a JVM execution fixture")
        (self.sources / "Board.java").write_text("changed source")
        with self.assertRaisesRegex(ValueError, "source"):
            create_index(self.analysis, self.manifest, self.artifact, self.sources, "bad")

    def test_source_list_cannot_override_an_earlier_hash(self):
        current = self.manifest["sourceFiles"][0]
        for extra in (current, dict(current, sha256="0" * 64), {}, None):
            manifest = dict(self.manifest, sourceFiles=[extra, current])
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "manifest source"):
                create_index(self.analysis, manifest, self.artifact, self.sources, "invalid")

    def test_source_tree_order_matches_java_paths_across_nested_packages(self):
        paths = ["Board.java", "part.java", "part/Entry.java"]
        (self.sources / "part").mkdir()
        for path in paths[1:]:
            (self.sources / path).write_text("class Example {}")
        entries = [{"path": p, "sha256": file_digest(self.sources / p)} for p in paths]
        raw = "".join(item["path"] + "\0" + item["sha256"] + "\n" for item in entries)
        self.analysis["input"]["sourceTreeSha256"] = hashlib.sha256(raw.encode()).hexdigest()
        self.manifest["sourceFiles"] = entries[::-1]
        create_index(self.analysis, self.manifest, self.artifact, self.sources, "nested")

    def test_exact_declarations_do_not_guess_generation_or_runtime_implementation(self):
        source = dict(self.method, name="read", hasBody=True, abstract=False, native=False)
        extra = dict(source, descriptor="(J)V")
        contract = dict(source, name="fetch", hasBody=False, abstract=True)
        self.analysis["tools"]["javaparser"]["methods"] = [source, contract]
        self.analysis["tools"]["wala"]["methods"] = [source, extra, contract]
        index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "run-B")
        save_index(index, self.root / "history")
        saved = load_index(self.root / "history", "run-B")

        def describe(method):
            return evidence.declaration_evidence(saved, evidence.method_key(method))

        self.assertEqual("MATCHED", describe(source)["status"])
        result = describe(extra)
        self.assertEqual(("PARTIAL", "NOT_INDEXED", "WITH_BODY"),
                         (result["status"], result["javaparser"], result["wala"]))
        self.assertEqual("ABSTRACT", describe(contract)["wala"])
        self.assertEqual("MISMATCH", describe(dict(source, module="remote"))["status"])
        self.assertEqual("UNRESOLVED", describe(dict(source, **{"class": "other.Owner"}))["status"])
        self.assertEqual("HISTORY_NOT_COLLECTED", evidence.declaration_evidence(None, ())["reason"])
        self.assertEqual(index, saved)

    def test_declarations_keep_missing_duplicate_and_conflicting_flags_visible(self):
        item = dict(self.method, hasBody=True, abstract=False, native=False)
        self.analysis["tools"]["wala"]["methods"] = [item]
        for methods, expected in (([self.method], "UNKNOWN"), ([item, item], "AMBIGUOUS"),
                                  ([dict(item, native=True)], "UNKNOWN"), ([], "NOT_INDEXED"),
                                  ([dict(item, hasBody=1)], "UNKNOWN")):
            with self.subTest(expected=expected):
                self.analysis["tools"]["javaparser"]["methods"] = methods
                index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "run-C")
                result = evidence.declaration_evidence(index, evidence.method_key(item))
                self.assertEqual(expected, result["javaparser"])
                self.assertEqual("PARTIAL", result["status"])

    def test_call_diagnostics_preserve_missing_targets_and_separate_external_declarations(self):
        target = dict(self.method, **{"class": "lib.Parent", "name": "lookup"})
        other = dict(self.method, descriptor="(I)V")
        source = self.analysis["tools"]["javaparser"]
        source["unresolved"] = [dict(caller=self.method, line=n, reason="call-resolution-failed")
                                for n in range(1, 23)]
        source["excluded"] = [dict(caller=method, target=target, line=45,
                                   reason="outside-include-package-call", ignored="private")
                              for method in (self.method, other)]
        self.analysis["tools"]["wala"]["unresolved"] = []
        index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "calls")
        result = evidence.declaration_evidence(index, evidence.method_key(self.method))["callDiagnostics"]
        self.assertEqual(0, result["wala"]["unresolved"]["count"])
        self.assertIsNone(result["wala"]["excluded"])
        unresolved = result["javaparser"]["unresolved"]
        self.assertEqual((22, 20, True), (unresolved["count"], len(unresolved["sites"]), unresolved["truncated"]))
        self.assertNotIn("target", unresolved["sites"][0])
        self.assertEqual([{"line": 45, "reason": "outside-include-package-call",
                           "target": list(evidence.method_key(target))}], result["javaparser"]["excluded"]["sites"])

    def test_incomplete_call_keys_are_not_a_zero_count_or_an_inferred_target(self):
        source = self.analysis["tools"]["javaparser"]
        source["excluded"] = []
        for invalid in (None, {"caller": {"class": "Other"}, "reason": "unknown"},
                        {"caller": self.method, "reason": "unknown", "target": {"name": "read"}},
                        {"caller": self.method, "reason": "unknown", "line": False}):
            with self.subTest(invalid=invalid):
                source["unresolved"] = [invalid]
                index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "malformed")
                result = evidence.declaration_evidence(index, evidence.method_key(self.method))
                self.assertIsNone(result["callDiagnostics"]["javaparser"]["unresolved"])
                self.assertEqual(0, result["callDiagnostics"]["javaparser"]["excluded"]["count"])

    def test_call_target_must_be_in_the_same_analyzer_and_exact_module(self):
        target = dict(self.method, name="read")
        overload = dict(target, descriptor="(I)V")
        other = dict(target, module="elsewhere")
        tools = self.analysis["tools"]
        tools["javaparser"]["methods"].append(overload)
        tools["wala"]["methods"].append(target)
        tools["javaparser"]["calls"] = [
            dict(caller=self.method, target=dest, line=number, kind="declared-call")
            for number, dest in enumerate([target, overload, other, target], 31)]
        tools["javaparser"]["calls"].append(
            dict(caller=overload, target=other, line=35, kind="declared-call"))
        tools["wala"]["calls"] = [dict(caller=self.method, target=target, bytecodeIndex=2, kind="possible-call")]
        index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "cross-adapter")
        before = copy.deepcopy(index)
        result = evidence.declaration_evidence(index, evidence.method_key(self.method))["callDiagnostics"]
        sites = result["javaparser"]["danglingCalls"]["sites"]
        self.assertEqual([31, 33, 34], [s["line"] for s in sites])
        self.assertEqual(["TARGET_NOT_INDEXED"] * 3, [s["reason"] for s in sites])
        self.assertEqual("elsewhere", sites[1]["target"][0])
        self.assertEqual(0, result["wala"]["danglingCalls"]["count"])
        self.assertEqual(before, index)

    def test_duplicate_call_endpoints_are_not_unique_or_missing_declarations(self):
        target = dict(self.method, **{"class": "archive.Shelf", "name": "load"})
        overload = dict(target, descriptor="(J)V")
        tools = self.analysis["tools"]
        for tool in tools.values():
            tool["calls"] = [dict(caller=self.method, target=target, line=i) for i in range(21)]
        tools["wala"]["methods"] = [self.method, target, overload, overload]
        for callers, targets in ((1, 2), (3, 1), (2, 2), (0, 2), (2, 0)):
            with self.subTest(callers=callers, targets=targets):
                tools["javaparser"]["methods"] = [self.method] * callers + [target] * targets
                index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "duplicates")
                result = evidence.declaration_evidence(index, evidence.method_key(self.method),
                                                       diagnostic_offset=20)["callDiagnostics"]
                self.assertEqual(0, result["wala"]["ambiguousCalls"]["count"])
                source = result["javaparser"]
                self.assertEqual(21 if 0 in (callers, targets) else 0, source["danglingCalls"]["count"])
                group = source["ambiguousCalls"]
                self.assertEqual(21, group["count"])
                self.assertEqual([{"reason": "AMBIGUOUS_DECLARATION", "line": 20,
                                   "callerCount": callers, "targetCount": targets,
                                   "target": list(evidence.method_key(target))}], group["sites"])
                self.assertIsNone(group["nextOffset"])

    def test_diagnostic_pages_keep_counts_and_analyzer_positions(self):
        tool = self.analysis["tools"]["wala"]
        tool["calls"] = [dict(caller=self.method, target=dict(self.method, name="missing"),
                              bytecodeIndex=n, kind="possible-call") for n in range(41)]
        tool["unresolved"] = [dict(caller=self.method, bytecodeIndex=n, reason="unknown") for n in range(21)]
        index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "pages")
        key = evidence.method_key(self.method)

        def page(offset):
            return evidence.declaration_evidence(index, key, diagnostic_offset=offset)["callDiagnostics"]["wala"]

        positions = []
        offset = 0
        while offset is not None:
            group = page(offset)["danglingCalls"]
            self.assertEqual(41, group["count"])
            self.assertLessEqual(len(group["sites"]), 20)
            positions.extend(site["bytecodeIndex"] for site in group["sites"])
            self.assertIn(group["nextOffset"], (offset + 20, None))
            offset = group["nextOffset"]
        self.assertEqual(list(range(41)), positions)
        self.assertEqual(20, page(20)["unresolved"]["sites"][0]["bytecodeIndex"])
        self.assertEqual([], page(60)["danglingCalls"]["sites"])
        for invalid in (-1, True, 2.5):
            with self.assertRaises(ValueError):
                page(invalid)

    def test_dangling_calls_distinguish_missing_inputs_and_missing_caller(self):
        tool = self.analysis["tools"]["wala"]
        tool["methods"] = []
        tool["calls"] = [dict(caller=self.method, target=self.method, bytecodeIndex=6)]

        def group():
            index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "no-caller")
            result = evidence.declaration_evidence(index, evidence.method_key(self.method))
            return result["callDiagnostics"]["wala"]["danglingCalls"]

        self.assertEqual("CALLER_AND_TARGET_NOT_INDEXED", group()["sites"][0]["reason"])
        for invalid in (None, [None], [{"caller": self.method}], [{"target": self.method}]):
            tool["calls"] = invalid
            self.assertIsNone(group())

    def test_unknown_location_is_distinct_from_an_invalid_location(self):
        tool = self.analysis["tools"]["wala"]
        for field in ("line", "bytecodeIndex"):
            for value in (-1, 0, -2, False):
                with self.subTest(field=field, value=value):
                    tool["calls"] = [{"caller": self.method, "target": dict(self.method, name="absent"),
                                      "kind": "possible-call", field: value}]
                    index = create_index(self.analysis, self.manifest, self.artifact, self.sources, "location")
                    result = evidence.declaration_evidence(index, evidence.method_key(self.method))
                    group = result["callDiagnostics"]["wala"]["danglingCalls"]
                    if type(value) is int and value >= -1:
                        self.assertEqual(value, group["sites"][0][field])
                    else:
                        self.assertIsNone(group)

    def test_empty_and_mutated_index_fail(self):
        self.analysis["tools"]["javaparser"]["methods"] = []
        self.analysis["tools"]["wala"]["methods"] = []
        with self.assertRaisesRegex(ValueError, "Empty"):
            create_index(self.analysis, self.manifest, self.artifact, self.sources, "empty")
        changed = copy.deepcopy(self.index)
        changed["buildIdentity"]["build"] = "new"
        with self.assertRaises(ValueError):
            query(changed, self.collection(self.span), self.trace)

    def test_parent_missing_is_partial_context_not_invented_call(self):
        span = dict(self.span, parentSpanId="3" * 16)
        result = query(self.index, self.collection(span), self.trace)
        self.assertEqual("external-or-not-collected", result["edges"][0]["parentState"])
        self.assertEqual("observed-span-parent", result["edges"][0]["relation"])
        self.assertEqual("PARTIAL", result["status"])

    def test_recursion_distinct_instances_and_collection_cap(self):
        child = dict(self.span, spanId="3" * 16, parentSpanId=self.span["spanId"])
        full = query(self.index, self.collection(self.span, child), self.trace)
        self.assertEqual(2, len(full["spans"]))
        capped = query(self.index, self.collection(self.span, child), self.trace, per_trace_limit=1)
        self.assertEqual("PARTIAL", capped["status"])
        self.assertIn("PER_TRACE_RECORD_LIMIT", capped["collectionReasons"])

    def test_conflicting_replay_is_not_silently_overwritten(self):
        self.assertEqual(1, len(query(self.index, self.collection(self.span, self.span), self.trace)["spans"]))
        with self.assertRaisesRegex(ValueError, "replay"):
            query(self.index, self.collection(self.span, dict(self.span, method="other")), self.trace)

    def test_otlp_logging_shape_and_payload_allowlist(self):
        attrs = [{"key": "jjamtong." + ("artifact.sha256" if k == "artifactSha256" else k),
                  "value": {"stringValue": v}} for k, v in self.identity.items()]
        attrs.append({"key": "jjamtong.config.sha256", "value": {"stringValue": "c" * 64}})
        raw_span = {"traceId": self.trace, "spanId": self.span["spanId"], "name": "secret span name",
                    "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in
                                   (("code.namespace", "fixture.Board"), ("code.function", "find"),
                                    ("db.query.text", "SECRET SQL"), ("url.full", "SECRET URL"))],
                    "events": [{"name": "SECRET exception body"}], "status": {"code": 2, "message": "SECRET"}}
        log = self.root / "raw.log"
        log.write_text('not JSON\n{"kind":"BUSINESS_OUTCOME"}\nINFO: ' + json.dumps({
            "resource": {"attributes": attrs}, "scopeSpans": [{"spans": [raw_span]}]}) + "\n")
        collection = read_otlp(log)
        self.assertEqual(1, len(collection["spans"]))
        self.assertTrue(collection["spans"][0]["error"])
        self.assertNotIn("SECRET", json.dumps(collection))
        self.assertEqual("OBSERVED", query(self.index, collection, self.trace)["status"])

    def test_no_spans_is_not_a_successful_execution_or_nonexecution_proof(self):
        result = query(self.index, self.collection(), self.trace)
        self.assertEqual("UNRESOLVED", result["status"])
        self.assertIn("NO_MATCHING_SPANS", result["collectionReasons"])
        self.assertEqual(build_identity(dict(self.identity, artifactSha256=self.identity["artifactSha256"].upper())),
                         self.identity)


if __name__ == "__main__":
    unittest.main()
