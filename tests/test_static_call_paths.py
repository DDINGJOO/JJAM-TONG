"""Regression and offline producer/consumer integration for approved Java paths."""
from __future__ import annotations

from copy import deepcopy
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Optional
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from jjamtong.tools.analysis_reuse import __main__ as cli
from jjamtong.tools.analysis_reuse import call_paths as reader

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "jjamtong/analyzers/java"
SCHEMA = "jjamtong.methods.v1"
KEY_FIELDS = ("module", "class", "name", "descriptor")
MODULE = "app"
IDENTITY = {"repository": "example/path-query", "revision": "synthetic-revision", "build": "verify-path",
            "module": MODULE, "artifactSha256": "1" * 64}
SOURCE_SHA = "2" * 64
ANALYZERS = ("javaparser", "wala")
JsonObject = dict[str, Any]
Method = dict[str, str]
PROOF: JsonObject = {}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def method(owner: str, name: str, descriptor: str = "(I)I") -> Method:
    return dict(zip(KEY_FIELDS, (MODULE, owner, name, descriptor)))


def settings(scope, entrypoint, java_version, java_vendor, versions) -> JsonObject:
    return {
        "schema": SCHEMA,
        "scope": scope,
        "provenance": {"adapterVersion": "0.2.4", "javaVersion": java_version, "javaVendor": java_vendor,
                       "maximumBytecodeRelease": 17, "dependencyMode": "published-Maven-Central-binaries"},
        "tools": {
            "javaparser": {"version": versions["javaparser"], "kind": "declaration-resolution", "languageLevel": "JAVA_17"},
            "wala": {"version": versions["wala"], "kind": "static-possible-call", "algorithm": "CHA",
                     "entrypoints": [entrypoint], "reflectionPolicy": "not-inferred", "applicationOnly": True,
                     "reachability": "entrypoint-reachable-call-edges-only"},
        },
    }


def approval(path: Path, identity: dict[str, str], source_sha: str, config: JsonObject) -> JsonObject:
    return {"analysisSha256": sha(path.read_bytes()), "buildIdentity": identity, "sourceTreeSha256": source_sha,
            "scope": config["scope"], "configSha256": sha(canonical(config))}


def invoke(path, allowed: Optional[JsonObject], start: Optional[Method], end: Optional[Method],
           *options: str, module_process: bool = False, cwd: Path = ROOT) -> tuple[Optional[int], JsonObject]:
    args = ["call-paths", "--analysis", str(path), *options]
    if allowed is not None:
        args += ["--approval", json.dumps(allowed)]
    for flag, key in (("--from", start), ("--to", end)):
        if key is not None:
            args += [flag, *(key[field] for field in KEY_FIELDS if field in key)]
    if module_process:
        env = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE")}
        env["PYTHONPYCACHEPREFIX"] = str(cwd / "interpreter-cache")
        result = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.analysis_reuse", *args],
                                cwd=cwd, env=env, capture_output=True, text=True, timeout=4)
        if result.stderr:
            raise AssertionError("consumer wrote to stderr")
        return result.returncode, json.loads(result.stdout)
    with StringIO() as output, redirect_stdout(output):
        status = cli.main(args)
        return status, json.loads(output.getvalue())


def paths(result: JsonObject, name: str) -> list[JsonObject]:
    return result["analyzers"][name]["paths"]


class StaticCallPaths(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "published.json"
        self.start = method("sample.launch.Launch", "start")
        self.bridge = method("sample.flow.Bridge", "move")
        self.middle = method("sample.flow.Worker", "call")
        self.end = method("sample.store.Finish", "save")
        self.overload = method("sample.store.Finish", "save", "(Ljava/lang/String;)I")
        self.mixed = method("sample.store.Finish", "discard")
        self.config = settings({"includePackage": "sample", "excludedPackages": ["sample.internal"]},
                               method("sample.launch.Launch", "main", "([Ljava/lang/String;)V"),
                               "21", "Synthetic Vendor", {"javaparser": "1", "wala": "2"})
        self.body: JsonObject = deepcopy(self.config)
        self.body.update(status="complete-with-limitations", module=MODULE,
                         metadata=dict(IDENTITY, privateInputPath="/private/never-publish.java"),
                         input={"artifactSha256": IDENTITY["artifactSha256"], "sourceTreeSha256": SOURCE_SHA,
                                "metadataInputSha256": "3" * 64, "classInputSha256": IDENTITY["artifactSha256"]})
        relations = {"javaparser": [(self.start, self.bridge), (self.bridge, self.end), (self.middle, self.mixed)],
                     "wala": [(self.start, self.bridge), (self.bridge, self.end), (self.start, self.middle),
                              (self.middle, self.end), (self.bridge, self.start)]}
        for name, pairs in relations.items():
            kind = "declared-call" if name == "javaparser" else "possible-call"
            calls = [dict(caller=caller, target=target, kind=kind, source="/private/never-publish.java")
                     for caller, target in reversed(pairs)]
            keys = [self.start, self.bridge, self.middle, self.end, self.overload, self.mixed]
            methods = [dict(key, reachable=True) for key in keys] if name == "wala" else keys
            self.body["tools"][name].update(methods=methods, calls=calls, unresolved=[], excluded=[])

    def publish(self, *, expected: Optional[JsonObject] = None) -> JsonObject:
        self.path.write_bytes(canonical(self.body) + b"\n")
        return approval(self.path, IDENTITY, SOURCE_SHA, self.config if expected is None else expected)

    def assert_rejected(self, observed, status, reason):
        self.assertEqual(observed, (2, {"status": status, "reason": reason, "observation": "NOT_COLLECTED"}))

    def test_ordered_paths_exact_overload_and_no_mixing(self):
        allowed = self.publish()
        code, result = invoke(self.path, allowed, self.start, self.end, module_process=True)
        self.assertEqual((code, result["status"], result["observation"]), (0, "FOUND", "NOT_COLLECTED"))
        self.assertNotIn("/private/", json.dumps(result))
        self.assertEqual([p["methods"] for p in paths(result, "javaparser")], [[self.start, self.bridge, self.end]])
        self.assertEqual([p["methods"] for p in paths(result, "wala")], [[self.start, self.bridge, self.end],
                                                                       [self.start, self.middle, self.end]])
        for name in ("javaparser", "wala"):
            self.assertTrue(all(hop["commonEvidence"] == ["javaparser", "wala"]
                                for hop in paths(result, name)[0]["edges"]))
        self.assertTrue(all(hop == {"kind": "possible-call"} for hop in paths(result, "wala")[1]["edges"]))
        for end in (self.overload, self.mixed):
            code, result = invoke(self.path, allowed, self.start, end)
            self.assertEqual((code, result["status"]), (0, "NO_PATH"))
            self.assertEqual([paths(result, name) for name in ANALYZERS], [[], []])
        _, reverse = invoke(self.path, allowed, self.bridge, self.start)
        self.assertEqual(paths(reverse, "wala")[0]["edges"], [{"kind": "possible-call"}])
        _, cycle = invoke(self.path, allowed, self.start, self.start)
        self.assertEqual(paths(cycle, "wala")[0]["methods"], [self.start, self.bridge, self.start])

    def test_rejects_before_disclosing_paths_or_identity(self):
        allowed = self.publish()
        with patch.object(reader.os, "open", side_effect=AssertionError("read without approval")):
            for missing in (None, dict(allowed, buildIdentity={}), dict(allowed, scope={})):
                self.assert_rejected(invoke(self.path, missing, self.start, self.end), "UNKNOWN", "READ_APPROVAL_MISSING")
            self.assert_rejected(invoke(self.path, allowed, self.start, {"module": MODULE}), "UNKNOWN", "ENDPOINT_MISSING")
        self.assert_rejected(invoke(self.path, allowed, self.start, dict(self.end, descriptor="void()")),
                             "UNSUPPORTED", "INVALID_METHOD_IDENTITY")
        self.assert_rejected(invoke(self.path, allowed, self.start, dict(self.end, module="other")),
                             "MISMATCH", "APPROVED_SCOPE_MISMATCH")
        self.assert_rejected(invoke(self.path, allowed, self.start, dict(self.end, **{"class": "sample.internal.Hidden"})),
                             "MISMATCH", "APPROVED_SCOPE_MISMATCH")
        with self.path.open("ab") as file:
            file.write(b" ")
        self.assert_rejected(invoke(self.path, allowed, self.start, self.end), "MISMATCH", "PUBLICATION_DIGEST_MISMATCH")
        for key, reason, value in (
                ("sourceTreeSha256", "SOURCE_TREE_MISMATCH", "7" * 64),
                ("configSha256", "ANALYSIS_CONFIGURATION_MISMATCH", "8" * 64),
                ("scope", "APPROVED_SCOPE_MISMATCH", {"includePackage": "sample", "excludedPackages": []})):
            self.assert_rejected(invoke(self.path, dict(self.publish(), **{key: value}), self.start, self.end),
                                 "MISMATCH", reason)
        for field in IDENTITY:
            value = "f" * 64 if field == "artifactSha256" else "other-identity"
            other = dict(IDENTITY, **{field: value})
            self.assert_rejected(invoke(self.path, dict(self.publish(), buildIdentity=other), self.start, self.end),
                                 "MISMATCH", "BUILD_IDENTITY_MISMATCH")
        self.body["tools"]["wala"]["version"] = "3"
        self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                             "MISMATCH", "ANALYSIS_CONFIGURATION_MISMATCH")
        self.body["tools"]["wala"]["version"] = self.config["tools"]["wala"]["version"]
        self.body["input"]["classInputSha256"] = "9" * 64
        self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                             "MISMATCH", "CLASS_INPUT_MISMATCH")

    def test_missing_and_unsupported_evidence(self):
        allowed = self.publish()
        self.assert_rejected(invoke(self.path, allowed, self.start, dict(self.end, name="missing")),
                             "UNKNOWN", "ENDPOINT_NOT_UNIQUELY_INDEXED")
        self.assert_rejected(invoke(self.path.with_name("absent"), allowed, self.start, self.end),
                             "UNKNOWN", "PUBLICATION_UNREADABLE")
        with patch.object(reader.os, "open", side_effect=PermissionError("private file name")):
            self.assert_rejected(invoke(self.path, allowed, self.start, self.end), "UNKNOWN", "PUBLICATION_UNREADABLE")
        scope = self.body.pop("scope")
        self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                             "UNKNOWN", "INPUT_PROVENANCE_UNAVAILABLE")
        for invalid in (None, [], {}, dict(scope, excludedPackages="sample.internal")):
            with self.subTest(scope=invalid):
                self.body["scope"] = invalid
                self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                                     "UNKNOWN", "INPUT_PROVENANCE_UNAVAILABLE")
        self.body["scope"] = scope
        self.assertEqual(invoke(self.path, self.publish(), self.start, self.end)[1]["status"], "FOUND")
        for field in ("artifactSha256", "sourceTreeSha256", "metadataInputSha256", "classInputSha256"):
            with self.subTest(input_field=field):
                saved = self.body["input"].pop(field)
                self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                                     "UNKNOWN", "INPUT_PROVENANCE_UNAVAILABLE")
                self.body["input"][field] = saved
        self.body["tools"]["wala"]["kind"] = "runtime-edges"
        self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                             "UNSUPPORTED", "UNSUPPORTED_ANALYZER_CONFIGURATION")
        self.body["tools"]["wala"]["kind"] = self.config["tools"]["wala"]["kind"]
        del self.body["tools"]["wala"]["version"]
        self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                             "UNKNOWN", "ANALYZER_PROVENANCE_UNAVAILABLE")
        self.body = {"status": "reused", "cacheKey": "receipt-only"}
        self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                             "UNSUPPORTED", "EXPECTED_METHODS_V1_PUBLICATION")
        self.path.write_bytes(b'{"schema":0,"schema":"jjamtong.methods.v1"}')
        self.assert_rejected(invoke(self.path, approval(self.path, IDENTITY, SOURCE_SHA, self.config), self.start, self.end),
                             "UNSUPPORTED", "INVALID_PUBLICATION_JSON")

    def test_publication_inventory_is_required_in_both_consumers(self):
        from jjamtong.tools.analysis_reuse import AnalysisRequest
        from jjamtong.tools.analysis_reuse.reuse import _validate_body

        scope = self.config["scope"]
        request = AnalysisRequest("synthetic", self.path.parent, self.path, self.path, MODULE, self.path.parent)
        snapshot = {"sourceDigest": SOURCE_SHA, "artifactDigest": IDENTITY["artifactSha256"], "options": scope}
        self.body["limitations"] = []
        intact = deepcopy(self.body)
        for analyzer in ANALYZERS:
            for field in ("methods", "calls"):
                for shape in ("missing", "empty", "object"):
                    with self.subTest(analyzer=analyzer, field=field, shape=shape):
                        self.body = deepcopy(intact)
                        tool = self.body["tools"][analyzer]
                        if shape == "missing":
                            del tool[field]
                        else:
                            tool[field] = [] if shape == "empty" else {"entry": tool[field][0]}
                        with self.assertRaises(ValueError):
                            _validate_body(self.body, request, snapshot)
                        for end in (self.end, self.overload):
                            self.assert_rejected(invoke(self.path, self.publish(), self.start, end),
                                                 "UNKNOWN", "GRAPH_EVIDENCE_UNAVAILABLE")

        self.body = intact
        _validate_body(self.body, request, snapshot)
        allowed = self.publish()
        for target, status in ((self.end, "FOUND"), (self.overload, "NO_PATH")):
            code, result = invoke(self.path, allowed, self.start, target)
            self.assertEqual((code, result["status"]), (0, status))

    def test_resolved_java_targets_do_not_create_caller_declarations(self):
        intact = deepcopy(self.body)
        candidates = [(method("sample.inputs.Input", "<init>", "()V"), "declared-constructor-call"),
                      (method("sample.records.Reading", "value", "()I"), "declared-call")]
        for target, kind in candidates:
            for source_case in ("implicit", "declared", "duplicate", "wrong-kind", "invalid-descriptor", "outside-scope"):
                for indexed in (True, False):
                    with self.subTest(kind=kind, source=source_case, bytecode_indexed=indexed):
                        self.body = deepcopy(intact)
                        source, bytecode = (self.body["tools"][name] for name in ANALYZERS)
                        if source_case in ("declared", "duplicate"):
                            source["methods"].extend([target] if source_case == "declared" else [target, target])
                        site: JsonObject = dict(caller=self.bridge, target=target, kind=kind)
                        if source_case == "wrong-kind":
                            site["kind"] = next(candidate for _, candidate in candidates if candidate != kind)
                        if source_case == "invalid-descriptor":
                            site["target"] = dict(target, descriptor="void()" if kind == "declared-call" else "()I")
                        if source_case == "outside-scope":
                            site["target"] = dict(target, **{"class": "sample.internal.Hidden"})
                        source["calls"].extend([site, dict(caller=target, target=self.overload, kind="declared-call")])
                        if indexed:
                            bytecode["methods"].append(dict(target, reachable=True))
                        bytecode["calls"].append(dict(caller=self.bridge, target=target, kind="possible-call"))

                        allowed = self.publish()
                        in_source = source_case in ("implicit", "declared")
                        observed = invoke(self.path, allowed, self.start, target)
                        if not (in_source or indexed):
                            self.assert_rejected(observed, "UNKNOWN", "ENDPOINT_NOT_UNIQUELY_INDEXED")
                        else:
                            code, result = observed
                            self.assertEqual((code, result["observation"]), (0, "NOT_COLLECTED"))
                            for analyzer, present in zip(ANALYZERS, (in_source, indexed)):
                                if present:
                                    routes = paths(result, analyzer)
                                    self.assertEqual([item["methods"] for item in routes], [[self.start, self.bridge, target]])
                                    self.assertEqual(routes[0]["edges"][-1].get("commonEvidence"),
                                                     list(ANALYZERS) if in_source and indexed else None)
                                else:
                                    self.assertEqual(result["analyzers"][analyzer]["status"], "UNKNOWN")
                                    self.assertNotIn("paths", result["analyzers"][analyzer])

                        _, downstream = invoke(self.path, allowed, self.start, self.overload)
                        self.assertEqual([item["methods"] for item in paths(downstream, "javaparser")],
                                         [[self.start, self.bridge, target, self.overload]] if source_case == "declared" else [])
                        self.assertEqual(paths(downstream, "wala"), [])
                        if source_case == "implicit":
                            _, from_target = invoke(self.path, allowed, target, self.overload)
                            self.assertEqual(paths(from_target, "javaparser"), [])
                            self.assertIn("START_DECLARATION_UNAVAILABLE", from_target["analyzers"]["javaparser"]["reasons"])
                        _, control = invoke(self.path, allowed, self.start, self.end)
                        for analyzer in ANALYZERS:
                            self.assertEqual(paths(control, analyzer)[0]["methods"], [self.start, self.bridge, self.end])

    def test_initializer_is_only_a_possible_bytecode_target(self):
        target = method("sample.inputs.Input", "<clinit>", "()V")
        source, bytecode = (self.body["tools"][name] for name in ANALYZERS)
        source["calls"].append(dict(caller=self.bridge, target=target, kind="declared-call"))
        bytecode["methods"].append(dict(target, reachable=True))
        bytecode["calls"].append(dict(caller=self.bridge, target=target, kind="possible-call"))
        for declared in (False, True):
            if declared:
                source["methods"].append(target)
            _, result = invoke(self.path, self.publish(), self.bridge, target)
            source_result = result["analyzers"]["javaparser"]
            self.assertEqual(source_result["status"], "PARTIAL" if declared else "UNKNOWN")
            self.assertFalse(source_result.get("paths"))
            self.assertIn("INVALID_STATIC_CALL", source_result["reasons"])
            self.assertEqual(paths(result, "wala")[0]["edges"], [{"kind": "possible-call"}])

    def test_wala_entrypoint_scope_is_independent_of_query_scope(self):
        intact = deepcopy(self.body)
        for boot in (False, True):
            for owner in ("sample.launch.Launch", "bootstrap.External", "sample.internal.Hidden"):
                with self.subTest(boot=boot, owner=owner):
                    self.body, config = deepcopy(intact), deepcopy(self.config)
                    root = method(owner, "main", "([Ljava/lang/String;)V")
                    config["tools"]["wala"]["entrypoints"] = [root]
                    if boot:
                        config["provenance"].update(dependencyMode="boot-nested-libraries-from-exact-artifact",
                                                    maximumBytecodeRelease=21)
                        config["tools"]["javaparser"]["languageLevel"] = "JAVA_21"
                        config["tools"]["wala"]["reachability"] = "all-included-concrete-methods-as-synthetic-roots"
                    self.body["provenance"] = config["provenance"]
                    for name in ANALYZERS:
                        self.body["tools"][name].update(config["tools"][name])
                    allowed = self.publish(expected=config)
                    observed = invoke(self.path, allowed, self.start, self.end)
                    out_of_scope = owner != "sample.launch.Launch"
                    if boot and out_of_scope:
                        self.assert_rejected(observed, "UNKNOWN", "ANALYZER_PROVENANCE_UNAVAILABLE")
                    else:
                        code, result = observed
                        self.assertEqual((code, result["status"]), (0, "FOUND"))
                        if out_of_scope:
                            self.assertNotIn(owner, json.dumps(result))
                        self.assertEqual(paths(result, "wala")[0]["methods"], [self.start, self.bridge, self.end])
                        if not boot and out_of_scope:
                            stale = dict(allowed, configSha256=sha(canonical(self.config)))
                            self.assert_rejected(invoke(self.path, stale, self.start, self.end),
                                                 "MISMATCH", "ANALYSIS_CONFIGURATION_MISMATCH")
                            self.assert_rejected(invoke(self.path, allowed, root, self.end),
                                                 "MISMATCH", "APPROVED_SCOPE_MISMATCH")

        main = self.config["tools"]["wala"]["entrypoints"][0]
        for invalid in (None, {}, [], [dict(main, module="different")], [dict(main, descriptor="bad")],
                        [dict(main, name="bootstrap")]):
            self.body = deepcopy(intact)
            self.body["tools"]["wala"]["entrypoints"] = invalid
            self.assert_rejected(invoke(self.path, self.publish(), self.start, self.end),
                                 "UNKNOWN", "ANALYZER_PROVENANCE_UNAVAILABLE")

    def test_wala_start_coverage_distinguishes_partial_from_no_path(self):
        intact = deepcopy(self.body)
        for reachable, reason in ((True, None), (False, "START_OUTSIDE_WALA_REACHABILITY"),
                                  (None, "START_WALA_REACHABILITY_UNAVAILABLE"),
                                  ("false", "START_WALA_REACHABILITY_UNAVAILABLE")):
            for claimed_edge in (False, True):
                with self.subTest(reachable=reachable, claimed_edge=claimed_edge):
                    self.body = deepcopy(intact)
                    bytecode = self.body["tools"]["wala"]
                    row = next(row for row in bytecode["methods"] if row["name"] == self.overload["name"]
                               and row["descriptor"] == self.overload["descriptor"])
                    if reachable is None:
                        del row["reachable"]
                    else:
                        row["reachable"] = reachable
                    if claimed_edge:
                        bytecode["calls"].append(dict(caller=self.overload, target=self.end, kind="possible-call"))
                    allowed = self.publish()
                    code, result = invoke(self.path, allowed, self.overload, self.end)
                    wala = result["analyzers"]["wala"]
                    expected_status = "PARTIAL" if reason else "FOUND" if claimed_edge else "NO_PATH"
                    self.assertEqual((code, result["status"], wala["status"], wala["source"]["analyzer"]),
                                     (0, expected_status, expected_status, "wala"))
                    expected_reasons = [reason] if reason else []
                    if reason and claimed_edge:
                        expected_reasons.append("WALA_CALLER_REACHABILITY_UNCONFIRMED")
                    self.assertEqual(wala["reasons"], expected_reasons)
                    self.assertEqual([route["methods"] for route in wala["paths"]],
                                     [[self.overload, self.end]] if reachable is True and claimed_edge else [])
                    _, control = invoke(self.path, allowed, self.start, self.end)
                    self.assertEqual(paths(control, "wala")[0]["methods"], [self.start, self.bridge, self.end])

    def test_wala_path_and_common_evidence_require_both_reachable_endpoints(self):
        intact = deepcopy(self.body)
        intact["tools"]["wala"]["calls"].append(dict(caller=self.middle, target=self.mixed, kind="possible-call"))
        shared = [self.start, self.bridge, self.end]
        wala_only = [self.start, self.middle, self.end]
        common = list(ANALYZERS)
        for node in (self.end, self.bridge):
            for reachable in (False, None, 1, True):
                with self.subTest(node=node, reachable=reachable):
                    self.body = deepcopy(intact)
                    row = next(row for row in self.body["tools"]["wala"]["methods"]
                               if all(row[field] == node[field] for field in KEY_FIELDS))
                    if reachable is None:
                        del row["reachable"]
                    else:
                        row["reachable"] = reachable
                    allowed = self.publish()
                    code, result = invoke(self.path, allowed, self.start, self.end, module_process=True)
                    confirmed = reachable is True
                    expected_status = "FOUND" if confirmed else "PARTIAL"
                    self.assertEqual((code, result["status"], result["observation"]),
                                     (0, expected_status, "NOT_COLLECTED"))
                    source, wala = (result["analyzers"][name] for name in ANALYZERS)
                    self.assertEqual((source["status"], wala["status"], wala["source"]["analyzer"]),
                                     ("FOUND", expected_status, "wala"))
                    expected_reasons = []
                    if not confirmed:
                        if node == self.bridge:
                            expected_reasons.append("WALA_CALLER_REACHABILITY_UNCONFIRMED")
                        expected_reasons.append("WALA_TARGET_REACHABILITY_UNCONFIRMED")
                    self.assertEqual(wala["reasons"], expected_reasons)
                    self.assertEqual([route["methods"] for route in source["paths"]], [shared])
                    self.assertEqual([edge.get("commonEvidence") for edge in source["paths"][0]["edges"]],
                                     [common if confirmed or node == self.end else None, common if confirmed else None])
                    expected_routes = [shared, wala_only] if confirmed else [wala_only] if node == self.bridge else []
                    self.assertEqual([route["methods"] for route in wala["paths"]], expected_routes)
                    if confirmed:
                        self.assertTrue(all(edge.get("commonEvidence") == common for edge in wala["paths"][0]["edges"]))

                    _, control = invoke(self.path, allowed, self.middle, self.mixed)
                    for name in ANALYZERS:
                        route, = paths(control, name)
                        self.assertEqual(route["methods"], [self.middle, self.mixed])
                        self.assertEqual(route["edges"][0].get("commonEvidence"), common)

    def test_module_exit_status_follows_aggregate_endpoint_result(self):
        intact = deepcopy(self.body)
        for missing_source in (None, self.start, self.end):
            for missing_bytecode in (None, self.start, self.end):
                with self.subTest(javaparser=missing_source, wala=missing_bytecode):
                    self.body = deepcopy(intact)
                    for name, missing in zip(ANALYZERS, (missing_source, missing_bytecode)):
                        if missing is None:
                            continue
                        tool = self.body["tools"][name]
                        tool["methods"] = [row for row in tool["methods"]
                                           if any(row[field] != missing[field] for field in KEY_FIELDS)]
                        tool["calls"] = [site for site in tool["calls"] if missing not in (site["caller"], site["target"])]
                    observed = invoke(self.path, self.publish(), self.start, self.end, module_process=True)
                    if missing_source is not None and missing_source == missing_bytecode:
                        self.assert_rejected(observed, "UNKNOWN", "ENDPOINT_NOT_UNIQUELY_INDEXED")
                        continue
                    code, result = observed
                    expected = ("UNKNOWN" if missing_source and missing_bytecode else
                                "PARTIAL" if missing_source or missing_bytecode else "FOUND")
                    self.assertEqual((code, result["status"]), (2 if expected == "UNKNOWN" else 0, expected))
                    for name, missing in zip(ANALYZERS, (missing_source, missing_bytecode)):
                        source = result["analyzers"][name]
                        self.assertEqual(source["source"]["analyzer"], name)
                        if missing is not None:
                            self.assertEqual(source["status"], "UNKNOWN")
                            self.assertNotIn("paths", source)
                        else:
                            self.assertEqual(source["paths"][0]["methods"], [self.start, self.bridge, self.end])

    def test_partial_paths_retain_attributed_limits_and_gaps(self):
        self.body["tools"]["javaparser"]["unresolved"] = [{"reason": "call-resolution-failed", "caller": self.bridge}]
        allowed = self.publish()
        for options, reason in ((["--max-depth", "1"], "DEPTH_LIMIT"), (["--max-paths", "1"], "PATH_LIMIT")):
            _, result = invoke(self.path, allowed, self.start, self.end, *options)
            source, bytecode = (result["analyzers"][name] for name in ANALYZERS)
            self.assertEqual(result["status"], "PARTIAL")
            self.assertIn("call-resolution-failed", source["reasons"])
            self.assertEqual(source["source"]["analyzer"], "javaparser")
            self.assertEqual(bytecode["source"]["analyzer"], "wala")
            self.assertIn(reason, bytecode["reasons"])
        with patch.object(reader, "MAX_EDGE_VISITS", 1):
            _, limited = invoke(self.path, allowed, self.start, self.end)
        self.assertIn("EDGE_VISIT_LIMIT", limited["analyzers"]["wala"]["reasons"])
        source_tool = self.body["tools"]["javaparser"]
        diagnostics = source_tool.pop("unresolved")
        _, unclassified = invoke(self.path, self.publish(), self.start, self.end)
        source = unclassified["analyzers"]["javaparser"]
        self.assertEqual((source["status"], source["source"]["analyzer"]), ("PARTIAL", "javaparser"))
        self.assertEqual(source["reasons"], ["RESOLUTION_DIAGNOSTICS_UNAVAILABLE"])
        self.assertEqual(unclassified["analyzers"]["wala"]["status"], "FOUND")
        source_tool["unresolved"] = diagnostics
        methods = source_tool["methods"]
        for duplicate in (False, True):
            inventory = [*methods, self.bridge] if duplicate else [key for key in methods if key != self.bridge]
            source_tool["methods"] = inventory
            _, result = invoke(self.path, self.publish(), self.start, self.end)
            self.assertEqual(paths(result, "javaparser"), [])
            self.assertIn("CALL_ENDPOINT_NOT_UNIQUELY_INDEXED", result["analyzers"]["javaparser"]["reasons"])
            self.assertEqual([edge.get("commonEvidence") for edge in paths(result, "wala")[0]["edges"]],
                             [None if duplicate else list(ANALYZERS), None])

    def test_bounded_single_read_and_legacy_dispatch(self):
        allowed = self.publish()
        original_open = os.open
        with patch.object(reader.os, "open", wraps=original_open) as opened:
            invoke(self.path, allowed, self.start, self.end)
            opened.assert_called_once_with(str(self.path), os.O_RDONLY | os.O_NONBLOCK)
        with patch.object(reader, "MAX_BYTES", self.path.stat().st_size - 1):
            self.assert_rejected(invoke(self.path, allowed, self.start, self.end), "UNSUPPORTED", "PUBLICATION_BYTE_LIMIT")
        self.assert_rejected(invoke(self.path.parent, allowed, self.start, self.end),
                             "UNSUPPORTED", "EXPECTED_REGULAR_FILE")
        self.assert_rejected(invoke(self.path, allowed, self.start, self.end, "--analysis", str(self.path),
                                    module_process=True), "UNSUPPORTED", "INVALID_ARGUMENTS")
        with patch.object(reader.os, "O_NONBLOCK", None), patch.object(reader.os, "open") as opened:
            self.assert_rejected(invoke(self.path, allowed, self.start, self.end),
                                 "UNSUPPORTED", "NONBLOCKING_LOCAL_FILE_OPEN_UNAVAILABLE")
            opened.assert_not_called()
        from jjamtong.tools.analysis_reuse import AnalysisRequest, execute as exported_execute
        from jjamtong.tools.analysis_reuse import reuse

        self.assertIs(AnalysisRequest, reuse.AnalysisRequest)
        self.assertIs(exported_execute, reuse.execute)
        argv = [part for name in ("tenant", "cache", "source-root", "artifact", "metadata", "module", "java-home", "output")
                for part in ("--" + name, name)]
        with patch("jjamtong.tools.analysis_reuse.reuse.execute", return_value={"status": "reused"}) as execute, \
                StringIO() as output, redirect_stdout(output):
            self.assertIsNone(cli.main(argv))
            self.assertEqual(json.loads(output.getvalue()), {"status": "reused"})
        self.assertEqual(execute.call_args.args[0].module, "module")

    def test_documented_module_invocation_is_read_only(self):
        allowed = self.publish()
        root = self.path.parent
        for name in ("analysis_reuse", "method_evidence"):
            package = Path("jjamtong/tools") / name
            (root / package).mkdir(parents=True)
            for source in (ROOT / package).glob("*.py"):
                shutil.copyfile(source, root / package / source.name)
        # An eager import of the legacy lock module makes this command fail.
        (root / "fcntl.py").write_text('raise AssertionError("unexpected lock import")\n', encoding="utf-8")

        def snapshot():
            return {path.relative_to(root): sha(path.read_bytes()) if path.is_file() else None
                    for path in root.rglob("*")}

        before = snapshot()
        code, result = invoke(self.path, allowed, self.start, self.end, module_process=True, cwd=root)
        self.assertEqual((code, result["status"]), (0, "FOUND"))
        self.assertEqual(snapshot(), before)


def java_home() -> Optional[Path]:
    configured = (os.environ.get("JJAMTONG_TEST_JAVA_HOME") or os.environ.get("JDK21_HOME")
                  or os.environ.get("JJAMTONG_JAVA_HOME"))
    if configured:
        candidates = [Path(configured)]
    else:
        candidates = [Path(os.environ["JAVA_HOME"])] if os.environ.get("JAVA_HOME") else []
        javac = shutil.which("javac")
        if javac is not None:
            candidates.append(Path(javac).resolve().parents[1])
        candidates += sorted(Path("/Library/Java/JavaVirtualMachines").glob("*/Contents/Home"))
        candidates += sorted(Path("/usr/lib/jvm").glob("*"))
    for home in candidates:
        release = home / "release"
        if (release.is_file() and re.search(r'^JAVA_VERSION="21(?:\.|"|[-+])', release.read_text(), re.M)
                and all((home / "bin" / name).is_file() for name in ("javac", "jar", "java"))):
            return home.resolve()
    if configured:
        raise AssertionError("the supplied Java home is not a complete JDK 21")
    return None


def approved_jars(folder: Path, pins: dict[str, str], manifest: object, *,
                  allow_missing: bool = False) -> Optional[list[Path]]:
    if not isinstance(manifest, dict) or any(
        not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None for value in manifest.values()
    ):
        raise AssertionError("unsupported analyzer dependency manifest")
    if any(manifest.get(name) != expected for name, expected in pins.items()):
        raise AssertionError("approved manifest differs from repository dependency fingerprints")
    # The compiler runs in a temporary working directory.
    jars = {jar.name: jar for jar in sorted(folder.resolve().glob("*.jar"))}
    missing = manifest.keys() - jars.keys()
    if jars.keys() - manifest.keys() or (missing and not allow_missing):
        raise AssertionError("installed dependency classpath differs from the approved manifest")
    for name, jar in jars.items():
        if not jar.is_file() or sha(jar.read_bytes()) != manifest[name]:
            raise AssertionError("installed dependency differs from its approved fingerprint")
    return None if missing else list(jars.values())


def primary_checkout_dependencies() -> Optional[Path]:
    # Only linked checkouts need a second candidate. Never look in other
    # worktrees, build caches, or paths supplied by the publication.
    if not (ROOT / ".git").is_file():
        return None
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    common = Path(os.fsdecode(result.stdout.rstrip(b"\r\n")))
    if not common.is_absolute() or common.name != ".git" or not common.is_dir():
        return None
    return common.parent / ADAPTER.relative_to(ROOT) / "target/dependency"


def recorded_dependency_manifest() -> object:
    # The recorded replay supplies independent fingerprints for the full
    # offline classpath, including transitive JARs absent from upstream pins.
    recorded = ROOT / "docs/experiments/java-compact-integration-results.json"
    return json.loads(recorded.read_bytes())["historicalReplay"]["runtimeDependencySha256"]


def dependencies() -> Optional[tuple[list[Path], dict[str, str]]]:
    configured = os.environ.get("JJAMTONG_ANALYZER_DEPENDENCIES")
    external_manifest = os.environ.get("JJAMTONG_ANALYZER_DEPENDENCY_MANIFEST")
    folder = Path(configured) if configured else ADAPTER / "target/dependency"
    if not folder.is_dir():
        if configured:
            raise AssertionError("the supplied analyzer dependency directory is unavailable")
        if external_manifest:
            return None
    upstream = json.loads((ADAPTER / "dependency-provenance.json").read_bytes())
    pins: dict[str, str] = upstream["binarySha256"]
    build_manifest = ADAPTER / "target/dependency-sha256.json"
    if external_manifest:
        manifest = json.loads(Path(external_manifest).read_bytes())
    elif not configured and folder.is_dir() and build_manifest.is_file():
        metadata = json.loads(build_manifest.read_bytes())
        if metadata.get("schema") != "jjamtong.analysis-dependencies.v1":
            raise AssertionError("unsupported analyzer dependency manifest")
        entries = [(item["file"], item["sha256"]) for item in metadata["artifacts"]
                   if item["file"] != "java-call-analysis-0.1.0.jar"]
        manifest = dict(entries)
        if len(manifest) != len(entries):
            raise AssertionError("duplicate analyzer dependency in build manifest")
    else:
        manifest = recorded_dependency_manifest()
    automatic = not (configured or external_manifest)
    classpath = approved_jars(folder, pins, manifest, allow_missing=automatic)
    if classpath is None and automatic:
        primary = primary_checkout_dependencies()
        if primary is not None:
            # Approve the shared build from the current checkout's record.
            classpath = approved_jars(primary, pins, recorded_dependency_manifest(), allow_missing=True)
    if classpath is None:
        return None
    return classpath, {name: value["version"] for name, value in upstream["upstreams"].items()}


class TestDependencyApproval(unittest.TestCase):
    def test_classpath_compares_membership_and_fingerprints_before_compilation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root.resolve() / "jars"
            folder.mkdir()
            primary = folder / "primary.jar"
            transitive = folder / "transitive.jar"
            primary.write_bytes(b"test primary")
            transitive.write_bytes(b"test transitive")
            pins = {primary.name: sha(primary.read_bytes())}
            (root / "dependency-provenance.json").write_bytes(canonical({"binarySha256": pins, "upstreams": {}}))
            manifest_path = root / "approved.json"
            with patch.dict(os.environ, {"JJAMTONG_ANALYZER_DEPENDENCIES": str(folder)}, clear=True), \
                    patch.object(sys.modules[__name__], "ADAPTER", root):
                for pinned_hash_matches in (True, False):
                    for extra_hash_matches in (True, False):
                        with self.subTest(primary=pinned_hash_matches, transitive=extra_hash_matches):
                            manifest_path.write_bytes(canonical({
                                primary.name: pins[primary.name] if pinned_hash_matches else "c" * 64,
                                transitive.name: sha(transitive.read_bytes()) if extra_hash_matches else "b" * 64,
                            }))
                            with patch.dict(os.environ, {"JJAMTONG_ANALYZER_DEPENDENCY_MANIFEST": str(manifest_path)}):
                                if pinned_hash_matches and extra_hash_matches:
                                    self.assertEqual(dependencies(), ([primary, transitive], {}))
                                else:
                                    with self.assertRaises(AssertionError):
                                        dependencies()
            with self.assertRaisesRegex(AssertionError, "repository dependency"):
                approved_jars(folder, pins, {primary.name: "c" * 64})

    def test_recorded_classpath_requires_exact_membership_and_fingerprints(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {"primary.jar": b"recorded primary", "transitive.jar": b"recorded transitive"}
            pins = {"primary.jar": sha(files["primary.jar"])}
            recorded = root / "docs/experiments/java-compact-integration-results.json"
            recorded.parent.mkdir(parents=True)
            recorded.write_bytes(canonical({"historicalReplay": {"runtimeDependencySha256": {
                name: sha(content) for name, content in files.items()
            }}}))
            (root / "dependency-provenance.json").write_bytes(canonical({"binarySha256": pins, "upstreams": {}}))
            for relative, selection in (("target/dependency", "default"), ("vendor/jars", "absolute"),
                                        ("offline/lib", "relative")):
                folder = root.resolve() / relative
                folder.mkdir(parents=True)
                jars = [folder / name for name in files]
                env = {} if selection == "default" else {
                    "JJAMTONG_ANALYZER_DEPENDENCIES": os.path.relpath(folder) if selection == "relative" else str(folder)
                }
                with self.subTest(selection=selection), patch.dict(os.environ, env, clear=True), \
                        patch.multiple(sys.modules[__name__], ADAPTER=root, ROOT=root):
                    jars[0].write_bytes(files[jars[0].name])
                    if env:
                        with self.assertRaisesRegex(AssertionError, "differs from the approved manifest"):
                            dependencies()
                    else:
                        self.assertIsNone(dependencies())
                        jars[0].write_bytes(b"different primary")
                        with self.assertRaisesRegex(AssertionError, "differs from its approved fingerprint"):
                            dependencies()
                        jars[0].write_bytes(files[jars[0].name])
                    jars[1].write_bytes(files[jars[1].name])
                    self.assertEqual(dependencies(), (jars, {}))
                    jars[1].write_bytes(b"different transitive")
                    with self.assertRaisesRegex(AssertionError, "differs from its approved fingerprint"):
                        dependencies()
                    jars[1].write_bytes(files[jars[1].name])
                    (folder / "unknown.jar").write_bytes(b"unapproved extra")
                    with self.assertRaisesRegex(AssertionError, "differs from the approved manifest"):
                        dependencies()

    def test_linked_checkout_requires_one_complete_approved_classpath(self):
        primary_name, transitive_name = "api.jar", "runtime.jar"
        files = {primary_name: b"approved api", transitive_name: b"approved runtime"}
        fingerprints = {name: sha(content) for name, content in files.items()}
        installations = {
            "absent": {},
            "api-only": {primary_name: files[primary_name]},
            "runtime-only": {transitive_name: files[transitive_name]},
            "complete": files,
            "changed": {**files, transitive_name: b"changed runtime"},
            "extra": {**files, "unapproved.jar": b"unexpected runtime"},
        }
        for local, shared, selection, expected, find_primary in (
            ("absent", "complete", "automatic", "shared", True),
            ("api-only", "complete", "automatic", "shared", True),
            ("api-only", "runtime-only", "automatic", None, True),
            ("absent", "changed", "automatic", "fingerprint", True),
            ("absent", "extra", "automatic", "manifest", True),
            ("changed", "complete", "automatic", "fingerprint", False),
            ("complete", "changed", "automatic", "local", False),
            ("absent", "complete", "explicit-directory", "unavailable", False),
            ("api-only", "complete", "explicit-directory", "manifest", False),
            ("api-only", "complete", "explicit-manifest", "manifest", False),
            ("complete", "changed", "explicit-directory", "local", False),
        ):
            with self.subTest(local=local, primary=shared, selection=selection), \
                    tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                root = parent / "isolated checkout"
                primary = parent / "primary checkout"
                common = primary / ".git"
                common.mkdir(parents=True)
                # The Git probe is simulated without creating or modifying a repository.
                root.mkdir()
                (root / ".git").touch()
                component = Path("components/analysis")
                adapter = root / component
                local_folder = adapter / "target/dependency"
                primary_folder = primary / component / "target/dependency"
                adapter.mkdir(parents=True)
                (adapter / "dependency-provenance.json").write_bytes(canonical({
                    "binarySha256": {primary_name: fingerprints[primary_name]}, "upstreams": {},
                }))
                recorded = root / "docs/experiments/java-compact-integration-results.json"
                recorded.parent.mkdir(parents=True)
                recorded.write_bytes(canonical({"historicalReplay": {"runtimeDependencySha256": fingerprints}}))
                for folder, state in ((local_folder, local), (primary_folder, shared)):
                    if installations[state]:
                        folder.mkdir(parents=True)
                        for name, content in installations[state].items():
                            (folder / name).write_bytes(content)
                if shared == "changed":
                    # A manifest written beside stale bytes cannot approve the fallback.
                    (primary_folder.parent / "dependency-sha256.json").write_bytes(canonical({
                        "schema": "jjamtong.analysis-dependencies.v1",
                        "artifacts": [{"file": name, "sha256": sha(content)}
                                      for name, content in installations[shared].items()],
                    }))
                env = {}
                if selection == "explicit-directory":
                    env["JJAMTONG_ANALYZER_DEPENDENCIES"] = str(local_folder)
                elif selection == "explicit-manifest":
                    manifest = root / "approved.json"
                    manifest.write_bytes(canonical(fingerprints))
                    env["JJAMTONG_ANALYZER_DEPENDENCY_MANIFEST"] = str(manifest)
                command = subprocess.CompletedProcess(["git"], 0, os.fsencode(str(common)) + b"\n")
                with patch.dict(os.environ, env, clear=True), \
                        patch.multiple(sys.modules[__name__], ADAPTER=adapter, ROOT=root), \
                        patch.object(subprocess, "run", return_value=command) as git:
                    if expected is None:
                        self.assertIsNone(dependencies())
                    elif expected in ("local", "shared"):
                        selected = local_folder if expected == "local" else primary_folder
                        self.assertEqual(dependencies(), ([selected / name for name in sorted(files)], {}))
                    else:
                        with self.assertRaisesRegex(AssertionError, expected):
                            dependencies()
                    if find_primary:
                        git.assert_called_once_with(
                            ["git", "--no-optional-locks", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2,
                        )
                    else:
                        git.assert_not_called()


class OfflineJava:
    def __init__(self, home, directory, jars):
        self.home, self.directory = home, directory
        self.deadline = time.monotonic() + 48
        excluded = {"JDK_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVAC_OPTIONS", "CLASSPATH"}
        self.env = {name: value for name, value in os.environ.items() if name not in excluded}
        classes = directory / "analyzer-classes"
        classes.mkdir()
        dependencies_cp = os.pathsep.join(map(str, jars))
        self.run("javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "--release", "17", "-cp", dependencies_cp,
                 "-d", classes, *sorted(ADAPTER.glob("src/main/java/**/*.java")))
        self.cp = str(classes) + os.pathsep + dependencies_cp
        properties = self.run("java", "-XX:ActiveProcessorCount=2", "-XshowSettings:properties", "-version").stderr
        self.properties = dict(re.findall(r"^\s*(java\.(?:version|vendor)) = (.+)$", properties, re.M))

    def run(self, program, *args):
        result = subprocess.run([str(self.home / "bin" / program), *map(str, args)], cwd=self.directory,
                                env=self.env, capture_output=True, text=True,
                                timeout=max(0.1, self.deadline - time.monotonic()))
        if result.returncode:
            # This toolchain compiles only synthetic sources. Use relative labels
            # in diagnostics even if the local compiler names its input files.
            raise AssertionError(f"offline {program} failed ({result.returncode})\n" +
                                 result.stderr.replace(str(self.directory), "<work>").replace(str(ROOT), "<repo>")[-1500:])
        return result

    def publish(self, root, source_root, package, split, versions):
        source = root / source_root
        groups = {"Launch": "launch", "Stage": "work", "Finish": "data", "Worker": "spi", "Gate": "spi",
                  "WorkerImpl": "impl", "Alternate": "alt", "GateImpl": "data", "Input": "data", "Reading": "data"}
        packages = {name: f"{package}.{group}" if split else package for name, group in groups.items()}
        if split:
            packages["Bootstrap"] = "synthetic.bootstrap"
        owners = {name: f"{namespace}.{name}" for name, namespace in packages.items()}
        units = {
            "Launch": ("Worker", "Gate", "WorkerImpl", "GateImpl", "Stage",
                       "public class Launch {"
                       " public static void main(String[] args) { start(new WorkerImpl(), new GateImpl(), 2); }"
                       " public static int start(Worker worker, Gate gate, int value) {"
                       " return Stage.bridge(value) + worker.run(gate, value); } }"),
            "Stage": ("Finish", "Input", "Reading", "public class Stage {"
                      " public static int bridge(int value) { new Input(); return Finish.save(value) + new Reading(value).value(); }"
                      " public static int bridge(String value) { return Finish.save(value); } }"),
            "Input": ("public class Input { }",),
            "Reading": ("public record Reading(int value) { }",),
            "Finish": ("public class Finish { public static int save(int value) { return value; }"
                       " public static int save(String value) { return 0; } }",),
            "Worker": ("Gate", "public interface Worker { int run(Gate gate, int value); }"),
            "Gate": ("public interface Gate { int close(int value); }",),
            "WorkerImpl": ("Worker", "Gate", "Finish", "public class WorkerImpl implements Worker {"
                           " public int run(Gate gate, int value) { return Finish.save(value) + gate.close(value); } }"),
            "Alternate": ("Worker", "Gate", "public class Alternate implements Worker {"
                           " public int run(Gate gate, int value) { return value; } }"),
            "GateImpl": ("Gate", "public class GateImpl implements Gate { public int close(int value) { return value; } }"),
        }
        entrypoint = "Launch"
        if split:
            entrypoint = "Bootstrap"
            units[entrypoint] = ("Launch", "public class Bootstrap {"
                                 " public static void main(String[] args) { Launch.main(args); } }")
        for name, (*imports, java) in units.items():
            filename = source / (owners[name].replace(".", "/") + ".java")
            filename.parent.mkdir(parents=True, exist_ok=True)
            imported = "\n".join(f"import {owners[item]};" for item in imports if packages[item] != packages[name])
            filename.write_text(f"package {packages[name]};\n{imported}\n{java}\n", encoding="utf-8")

        classes = root / "classes"
        classes.mkdir()
        self.run("javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "--release", "17", "-d", classes,
                 *sorted(source.rglob("*.java")))
        artifact = root / "application.jar"
        self.run("jar", "-J-XX:ActiveProcessorCount=2", "--create", "--file", artifact, "-C", classes, ".")
        identity = dict(IDENTITY, artifactSha256=sha(artifact.read_bytes()))
        files = sorted((path.relative_to(source).as_posix(), sha(path.read_bytes())) for path in source.rglob("*.java"))
        source_sha = sha("".join(f"{relative}\0{signature}\n" for relative, signature in files).encode())
        metadata = root / "metadata.json"
        metadata.write_bytes(canonical(dict(identity, sourceState="clean",
                                            sourceFiles=[{"path": name, "sha256": signature} for name, signature in files])))
        scope = {"includePackage": package, "excludedPackages": [package + ".internal"]}
        config = settings(scope, method(owners[entrypoint], "main", "([Ljava/lang/String;)V"),
                          self.properties["java.version"], self.properties["java.vendor"], versions)
        output = root / "publication.json"
        self.run("java", "-XX:ActiveProcessorCount=2", "-XX:+UseSerialGC", "-Xmx768m", "-cp", self.cp,
                 "io.jjamtong.analysis.Main", "--source-root", source, "--artifact", artifact, "--metadata", metadata,
                 "--module", MODULE, "--include-package", package, "--exclude-package", package + ".internal",
                 "--entrypoint", owners[entrypoint], "--output", output)
        return output, approval(output, identity, source_sha, config), owners


class TestOfflinePublication(unittest.TestCase):
    def test_prior_format_boundary(self):
        input_path = os.environ.get("FLOW_PROOF_INPUT")
        if not input_path:
            raise unittest.SkipTest("prior-publication-not-provided")
        with Path(input_path).open("rb") as stream:
            payload = stream.read(reader.MAX_BYTES + 1)
        self.assertLessEqual(len(payload), reader.MAX_BYTES, "prior evidence exceeds read budget")
        prior = json.loads(payload)
        scope = {"includePackage": "sample", "excludedPackages": []}
        probe = method("sample.Source", "probe")
        config = settings(scope, probe, "21", "Synthetic Vendor", {"javaparser": "1", "wala": "2"})
        allowed = {"analysisSha256": sha(payload), "buildIdentity": IDENTITY, "scope": scope,
                   "sourceTreeSha256": SOURCE_SHA, "configSha256": sha(canonical(config))}
        expected = (2, {"status": "UNSUPPORTED", "reason": "EXPECTED_METHODS_V1_PUBLICATION", "observation": "NOT_COLLECTED"})
        observed = invoke(input_path, allowed, probe, probe, module_process=True)
        self.assertTrue(observed == expected, "prior input does not match its expected format boundary")
        evidence = prior.get("evidence") if isinstance(prior, dict) else None
        if not isinstance(evidence, dict) or "join" not in evidence:
            raise AssertionError("prior join is absent")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "join.json"
            path.write_bytes(canonical(evidence["join"]))
            joined = invoke(path, dict(allowed, analysisSha256=sha(path.read_bytes())), probe, probe, module_process=True)
        self.assertTrue(joined == expected, "the observation join does not match its expected format boundary")
        PROOF["prior"] = {"envelope": observed[1]["status"], "join": joined[1]["status"]}

    def analyze_layout(self, path, allowed, owners):
        def descriptor(name):
            return "L" + owners[name].replace(".", "/") + ";"

        start = method(owners["Launch"], "start", f"({descriptor('Worker')}{descriptor('Gate')}I)I")
        bridge = method(owners["Stage"], "bridge")
        worker = method(owners["WorkerImpl"], "run", f"({descriptor('Gate')}I)I")
        end = method(owners["Finish"], "save")
        code, result = invoke(path, allowed, start, end, module_process=True)
        self.assertEqual(code, 0, result.get("reason"))
        self.assertEqual(result["observation"], "NOT_COLLECTED")
        self.assertEqual(result["provenance"]["analysisSha256"], allowed["analysisSha256"])
        source_paths, bytecode_paths = paths(result, "javaparser"), paths(result, "wala")
        shared = [start, bridge, end]
        polymorphic = [start, worker, end]
        expected_wala = sorted((shared, polymorphic), key=lambda route: tuple(route[1][field] for field in KEY_FIELDS))
        self.assertEqual([route["methods"] for route in source_paths], [shared])
        self.assertEqual([route["methods"] for route in bytecode_paths], expected_wala)
        shared_bytecode = bytecode_paths[expected_wala.index(shared)]
        for route, kind in ((source_paths[0], "declared-call"), (shared_bytecode, "possible-call")):
            self.assertEqual(route["edges"], [{"kind": kind, "commonEvidence": list(ANALYZERS)}] * 2)
        only_wala = bytecode_paths[expected_wala.index(polymorphic)]
        self.assertEqual(only_wala["edges"], [
            {"kind": "possible-call"},
            {"kind": "possible-call", "commonEvidence": list(ANALYZERS)},
        ])

        publication = json.loads(path.read_bytes())
        java_methods = publication["tools"]["javaparser"]["methods"]
        implicit = (("constructor", method(owners["Input"], "<init>", "()V"), "declared-constructor-call"),
                    ("accessor", method(owners["Reading"], "value", "()I"), "declared-call"))
        implicit_hops = {}
        for label, target, source_kind in implicit:
            self.assertFalse(any(all(row[field] == target[field] for field in KEY_FIELDS) for row in java_methods))
            code, matched = invoke(path, allowed, start, target, module_process=True)
            self.assertEqual((code, matched["observation"]), (0, "NOT_COLLECTED"))
            for analyzer, kind in zip(ANALYZERS, (source_kind, "possible-call")):
                routes = paths(matched, analyzer)
                self.assertEqual([route["methods"] for route in routes], [[start, bridge, target]])
                self.assertEqual(routes[0]["edges"][-1], {"kind": kind, "commonEvidence": list(ANALYZERS)})
                self.assertTrue(all(edge["commonEvidence"] == list(ANALYZERS) for edge in routes[0]["edges"]))
            implicit_hops[label + "CommonHops"] = len(paths(matched, "javaparser")[0]["edges"])

        root = publication["tools"]["wala"]["entrypoints"][0]
        external_root = "Bootstrap" in owners
        if external_root:
            self.assertEqual(root, method(owners["Bootstrap"], "main", "([Ljava/lang/String;)V"))
            self.assertNotIn(root["class"], json.dumps(result))
            self.assertEqual(invoke(path, allowed, root, end, module_process=True),
                             (2, {"status": "MISMATCH", "reason": "APPROVED_SCOPE_MISMATCH", "observation": "NOT_COLLECTED"}))

        overload = method(owners["Finish"], "save", "(Ljava/lang/String;)I")
        gate = method(owners["Gate"], "close")
        negatives = {}
        for label, target in (("overload", overload), ("mixed", gate)):
            code, negative = invoke(path, allowed, start, target, module_process=True)
            self.assertEqual(code, 0, negative.get("reason"))
            self.assertEqual(negative["observation"], "NOT_COLLECTED")
            self.assertEqual([paths(negative, name) for name in ANALYZERS], [[], []])
            negatives[label] = [len(paths(negative, name)) for name in ANALYZERS]
        other_bridge = dict(bridge, descriptor=overload["descriptor"])
        code, overload_control = invoke(path, allowed, other_bridge, overload, module_process=True)
        self.assertEqual((code, overload_control["status"]), (0, "PARTIAL"))
        wala_outside = overload_control["analyzers"]["wala"]
        self.assertEqual((wala_outside["status"], wala_outside["source"]["analyzer"]), ("PARTIAL", "wala"))
        self.assertIn("START_OUTSIDE_WALA_REACHABILITY", wala_outside["reasons"])
        self.assertEqual([route["methods"] for route in paths(overload_control, "javaparser")], [[other_bridge, overload]])
        self.assertEqual(paths(overload_control, "wala"), [])
        code, reached = invoke(path, allowed, end, overload, module_process=True)
        self.assertEqual((code, reached["analyzers"]["wala"]["status"]), (0, "NO_PATH"))
        self.assertEqual(paths(reached, "wala"), [])
        code, mixed_suffix = invoke(path, allowed, worker, gate, module_process=True)
        self.assertEqual(code, 0, mixed_suffix.get("reason"))
        self.assertEqual([route["methods"] for route in paths(mixed_suffix, "javaparser")], [[worker, gate]])
        self.assertEqual(paths(mixed_suffix, "wala"), [])
        return (start, end), {"status": result["status"], "observation": result["observation"],
                              "commonHops": len(source_paths[0]["edges"]), "walaOnlyHops": len(only_wala["edges"]),
                              "externalRoot": external_root, "walaUnreachedStart": wala_outside["status"],
                              "walaReachedWithoutPath": reached["analyzers"]["wala"]["status"], **implicit_hops, **negatives}

    def test_real_publications(self):
        home, runtime = java_home(), dependencies()
        if home is None or runtime is None:
            unavailable = "jdk21-absent" if home is None else "analyzer-dependencies-absent"
            PROOF["producer"] = {"status": "NOT_COLLECTED", "reason": unavailable}
            if os.environ.get("FLOW_PROOF_INPUT"):
                setting = "JDK21_HOME" if home is None else "JJAMTONG_ANALYZER_DEPENDENCIES"
                self.fail(f"{unavailable}: set {setting} for the offline publication verification")
            raise unittest.SkipTest(unavailable)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jars, versions = runtime
            java = OfflineJava(home, root, jars)
            first, second = (
                java.publish(root / "single", "src/main/java", "sample.inventory", False, versions),
                java.publish(root / "multi", "applications/ledger/sources", "example.settlement", True, versions),
            )
            self.assertEqual({field for field in IDENTITY
                              if first[1]["buildIdentity"][field] != second[1]["buildIdentity"][field]}, {"artifactSha256"})
            outcomes = []
            for current, other in ((first, second), (second, first)):
                path, allowed, owners = current
                (start, end), observed = self.analyze_layout(path, allowed, owners)
                other_approval = other[1]
                for field, label, reason in (
                    ("buildIdentity", "swappedArtifact", "BUILD_IDENTITY_MISMATCH"),
                    ("analysisSha256", "swappedPublicationDigest", "PUBLICATION_DIGEST_MISMATCH"),
                ):
                    swapped = {**allowed, field: other_approval[field]}
                    rejection = invoke(path, swapped, start, end, module_process=True)
                    self.assertEqual(rejection, (2, {"status": "MISMATCH", "reason": reason,
                                                    "observation": "NOT_COLLECTED"}), label)
                    observed[label] = rejection[1]["status"]
                outcomes.append(observed)
            PROOF["producer"] = {"status": "VERIFIED", "layouts": outcomes}


class TestIntegrationPrerequisites(unittest.TestCase):
    def test_missing_producer_prerequisite_is_a_failure_only_in_proof_mode(self):
        integration = TestOfflinePublication("test_real_publications")
        module = sys.modules[__name__]
        for home, runtime, reason, setting in (
            (None, ([], {}), "jdk21-absent", "JDK21_HOME"),
            (Path("synthetic-jdk"), None, "analyzer-dependencies-absent", "JJAMTONG_ANALYZER_DEPENDENCIES"),
        ):
            for proof_mode in (False, True):
                with self.subTest(reason=reason, proof_mode=proof_mode):
                    env = {"FLOW_PROOF_INPUT": "unused.json"} if proof_mode else {}
                    with patch.dict(os.environ, env, clear=True), patch.dict(PROOF, clear=True), \
                            patch.object(module, "java_home", return_value=home), \
                            patch.object(module, "dependencies", return_value=runtime), \
                            patch.object(module, "OfflineJava") as compiler:
                        error = AssertionError if proof_mode else unittest.SkipTest
                        message = f"{reason}: set {setting}" if proof_mode else reason
                        with self.assertRaisesRegex(error, message):
                            integration.test_real_publications()
                        compiler.assert_not_called()
                        self.assertEqual(PROOF, {"producer": {"status": "NOT_COLLECTED", "reason": reason}})


def setUpModule():
    PROOF.clear()


def tearDownModule():
    if os.environ.get("FLOW_PROOF_INPUT") and PROOF:
        print("FLOW_PROOF " + json.dumps(PROOF, separators=(",", ":")), flush=True)


def load_tests(loader, suite, pattern):
    # The same unittest invocation also exercises the real cache API and its
    # existing failure cases after the module-entrypoint regression.
    from jjamtong.tools.analysis_reuse import test_reuse

    suite.addTests(loader.loadTestsFromModule(test_reuse))
    return suite


if __name__ == "__main__":
    unittest.main()
