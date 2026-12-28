"""Verify the one-index upstream CLI against synthetic and real WALA publications."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from jjamtong.tools.method_evidence import upstream_impact as reader
from jjamtong.tools.method_evidence.call_target_delta import compare_call_targets_from_indexes
from jjamtong.tools.method_evidence.evidence import create_index, digest, file_digest, save_index
from tests.test_static_call_paths import OfflineJava, ROOT, dependencies, java_home


def method(module, owner, name, descriptor="(I)I"):
    return {"module": module, "class": owner, "name": name, "descriptor": descriptor}


def ref(index):
    return {key: index[key] for key in ("analysisRunId", "indexSha256")}


def approve(path, index):
    return {
        "buildIdentity": deepcopy(index["buildIdentity"]),
        "publicationSha256": file_digest(path),
        "indexRef": ref(index),
        "configSha256": index["configSha256"],
        "scope": deepcopy(index["config"]["scope"]),
    }


def cli(comparison_path, index_path, approval, side, *options):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "jjamtong.tools.method_evidence.upstream_impact",
         "--comparison", str(comparison_path), "--index", str(index_path), "--approval",
         json.dumps(approval), "--side", side, *options],
        cwd=ROOT, capture_output=True, text=True, timeout=5,
    )
    if result.stderr:
        raise AssertionError(result.stderr)
    return result.returncode, json.loads(result.stdout)


def edge(owner, target, site=0):
    return {"caller": owner, "target": target, "kind": "possible-call", "bytecodeIndex": site}


class UpstreamImpactTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "private-index.json"
        self.selected = method("layers/job", "urn.sample.Job", "receive")
        self.overload = dict(self.selected, descriptor="(J)I")
        self.first = dict(self.selected, name="assemble")
        self.second = dict(self.selected, name="bridge")
        self.entry = dict(self.selected, name="main", descriptor="([Ljava/lang/String;)V")
        self.decoy = dict(self.selected, name="decoy")
        self.unconnected = dict(self.selected, name="unconnected")
        methods = [self.selected, self.overload, self.first, self.second, self.entry, self.decoy, self.unconnected]
        candidates = [
            edge(self.entry, self.second, 10), edge(self.entry, self.first, 9),
            edge(self.second, self.selected, 6), edge(self.first, self.selected, 3),
            edge(self.first, self.selected, 1), edge(self.selected, self.entry),
            edge(self.selected, self.selected), edge(self.decoy, self.overload),
        ]
        settings = {"version": "1.9.0", "algorithm": "CHA", "reflectionPolicy": "not-inferred",
                    "entrypoints": [self.entry]}
        identity = dict(repository="example/job", revision="a", build="same-label",
                        module=self.selected["module"], artifactSha256="a" * 64)
        self.index = {
            "schema": "jjamtong.method-index.v1", "analysisRunId": "before",
            "buildIdentity": identity, "input": {"artifactSha256": identity["artifactSha256"]},
            "config": {"schema": "jjamtong.methods.v1", "adapter": "0.2.4", "tools": {"wala": settings},
                       "scope": {"includePackage": "urn.sample", "excludedPackages": ["urn.sample.internal"]}},
            "provenance": {"adapterVersion": "0.2.4"}, "methods": methods,
            "staticEvidence": {
                "wala": dict(settings, kind="static-possible-call", applicationOnly=True,
                             reachability="entrypoint-reachable-call-edges-only",
                             methods=[dict(key, hasBody=True, reachable=True, abstract=False, native=False)
                                      for key in methods], calls=candidates, unresolved=[], excluded=[]),
                "javaparser": {"calls": [dict(edge(self.decoy, self.selected), kind="declared-call")]},
            },
        }

    def publish(self):
        self.index["configSha256"] = digest(self.index["config"])
        self.index.pop("indexSha256", None)
        self.index["indexSha256"] = digest(self.index)
        self.path.write_text(json.dumps(self.index), encoding="utf-8")
        approval = approve(self.path, self.index)
        selection = {
            "basis": "static-candidates", "analyzer": "wala", "caller": deepcopy(self.selected),
            "beforeBuild": deepcopy(self.index["buildIdentity"]), "beforeRef": ref(self.index),
            "configSha256": "b" * 64, "indexConfigSha256": {"before": self.index["configSha256"]},
        }
        return selection, approval

    def query(self, **limits):
        selection, approval = self.publish()
        return reader.upstream_impact(self.path, selection, approval, "before", **limits)

    def assert_refused(self, result, status, reason):
        self.assertEqual({"status": status, "reason": reason, "observation": "NOT_COLLECTED"}, result)

    def test_shortest_paths_have_call_direction_and_exact_overloads(self):
        selection, approval = self.publish()
        selection.update(afterPath="/private/other-side", common=[["invalid"]],
                         beforeOnly={"caller": self.decoy}, coverageReasons={"before": ["FABRICATED"]})
        with patch.object(reader.os, "open", wraps=os.open) as opened:
            result = reader.upstream_impact(self.path, selection, approval, "before")
        opened.assert_called_once_with(self.path, os.O_RDONLY | os.O_NONBLOCK)
        self.assertEqual("FOUND", result["status"])
        self.assertEqual("NOT_COLLECTED", result["observation"])
        self.assertEqual([path["methods"] for path in result["paths"]], [
            [self.first, self.selected], [self.second, self.selected], [self.entry, self.first, self.selected],
        ])
        final_edges = result["paths"][-1]["edges"]
        self.assertEqual(final_edges, [
            {"analyzer": "wala", "kind": "possible-call", "bytecodeIndex": 9, "recordIndex": 1},
            {"analyzer": "wala", "kind": "possible-call", "bytecodeIndex": 1, "recordIndex": 4},
        ])
        self.assertEqual(self.index["configSha256"], result["provenance"]["configSha256"])
        self.assertEqual("wala", result["provenance"]["analyzer"]["name"])

    def test_empty_result_and_limits(self):
        for limits, reason, expected in (
            ({"max_depth": 1}, "MAX_DEPTH_REACHED", [self.first, self.second]),
            ({"max_callers": 1}, "MAX_CALLERS_REACHED", [self.first]),
        ):
            with self.subTest(reason=reason):
                result = self.query(**limits)
                self.assertEqual(("PARTIAL", [reason]), (result["status"], result["reasons"]))
                self.assertEqual(expected, [path["caller"] for path in result["paths"]])
        self.assertEqual("FOUND", self.query(max_depth=2, max_callers=3)["status"])
        self.assert_refused(self.query(max_depth=True), "UNSUPPORTED", "INVALID_SEARCH_BUDGET")
        self.selected = self.unconnected
        result = self.query()
        self.assertEqual(("NO_PATH", []), (result["status"], result["paths"]))

    def test_ambiguous_unreachable_and_out_of_scope_edges_are_rejected(self):
        wala = self.index["staticEvidence"]["wala"]
        wala["methods"].append(deepcopy(wala["methods"][1]))  # Same exact overloaded declaration twice.
        wala["methods"][2]["reachable"] = False  # The shorter tie through assemble is unusable.
        unreadable = dict(self.selected, **{"class": "urn.sample.internal.Hidden"})
        wala["methods"].append(dict(wala["methods"][0], **unreadable))
        self.index["methods"].append(unreadable)
        wala["calls"] += [edge(unreadable, self.selected), edge(self.entry, unreadable)]
        wala["unresolved"] = [{"caller": self.entry, "reason": "no-included-CHA-target"}]
        result = self.query()
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual({"CALL_OWNER_UNKNOWN", "DECLARATION_AMBIGUOUS", "TARGET_AMBIGUOUS",
                          "TARGET_OUTSIDE_PACKAGE_SCOPE", "TARGET_REACHABILITY_UNVERIFIED", "UNRESOLVED_CALLS"},
                         set(result["reasons"]))
        self.assertEqual("staticEvidence.wala.calls[9]", result["reasonEvidence"]["TARGET_OUTSIDE_PACKAGE_SCOPE"])
        self.assertEqual("staticEvidence.wala.unresolved[0]", result["reasonEvidence"]["UNRESOLVED_CALLS"])
        self.assertEqual([path["methods"] for path in result["paths"]],
                         [[self.second, self.selected], [self.entry, self.second, self.selected]])
        self.selected = self.overload
        ambiguous = self.query()
        self.assertEqual(("PARTIAL", ["SELECTED_CALLER_AMBIGUOUS"], []),
                         (ambiguous["status"], ambiguous["reasons"], ambiguous["paths"]))

    def test_missing_required_evidence_is_distinct_from_gaps(self):
        wala = self.index["staticEvidence"]["wala"]
        del wala["unresolved"]
        wala["calls"][4]["bytecodeIndex"] = False
        result = self.query()
        self.assertEqual(("PARTIAL", ["CALL_SITE_UNKNOWN", "DIAGNOSTICS_NOT_COLLECTED"]),
                         (result["status"], result["reasons"]))
        self.assertEqual(3, result["paths"][0]["edges"][0]["bytecodeIndex"])
        self.selected = dict(self.selected, name="missing")
        self.assert_refused(self.query(), "UNKNOWN", "SELECTED_CALLER_NOT_INDEXED")
        self.selected = self.first
        del wala["calls"]
        self.assert_refused(self.query(), "UNKNOWN", "WALA_GRAPH_NOT_COLLECTED")
        del self.index["input"]["artifactSha256"]
        self.assert_refused(self.query(), "UNKNOWN", "INDEX_PROVENANCE_INCOMPLETE_OR_INVALID")

    def test_selection_and_approval_are_cross_checked_before_open(self):
        selection, approval = self.publish()
        before_build = selection["beforeBuild"]
        with patch.object(reader.os, "open", side_effect=AssertionError("opened without matching approval")):
            for field, value in before_build.items():
                with self.subTest(build_field=field):
                    changed = dict(before_build, **{field: "9" * 64 if field == "artifactSha256" else value + "-other"})
                    self.assert_refused(reader.upstream_impact(
                        self.path, dict(selection, beforeBuild=changed), approval, "before"),
                        "MISMATCH", "BUILD_IDENTITY_MISMATCH")
            for field in ("analysisRunId", "indexSha256"):
                changed = dict(selection["beforeRef"], **{field: "9" * 64 if field == "indexSha256" else "wrong"})
                self.assert_refused(reader.upstream_impact(
                    self.path, dict(selection, beforeRef=changed), approval, "before"),
                    "MISMATCH", "INDEX_REFERENCE_MISMATCH")
            self.assert_refused(reader.upstream_impact(
                self.path, dict(selection, indexConfigSha256={"before": selection["configSha256"]}), approval, "before"),
                "MISMATCH", "INDEX_CONFIGURATION_MISMATCH")
            self.assert_refused(reader.upstream_impact(self.path, selection, None, "before"),
                                "UNKNOWN", "READ_APPROVAL_INCOMPLETE_OR_INVALID")
            self.assert_refused(reader.upstream_impact(self.path, selection, approval, "after"),
                                "UNKNOWN", "COMPARISON_SELECTION_INCOMPLETE_OR_INVALID")
            outside = dict(self.selected, **{"class": "urn.sample.internal.Hidden"})
            self.assert_refused(reader.upstream_impact(self.path, dict(selection, caller=outside), approval, "before"),
                                "MISMATCH", "APPROVED_SCOPE_MISMATCH")
            with patch.object(reader.os, "open", side_effect=PermissionError("private-index.json")):
                self.assert_refused(reader.upstream_impact(self.path, selection, approval, "before"),
                                    "ACCESS_RESTRICTED", "INDEX_ACCESS_RESTRICTED")

    def test_pins_are_verified_against_the_file_and_parse_is_bounded(self):
        selection, approval = self.publish()
        changed_scope = dict(approval["scope"], excludedPackages=[])
        self.assert_refused(reader.upstream_impact(self.path, selection, dict(approval, scope=changed_scope), "before"),
                            "MISMATCH", "APPROVED_SCOPE_MISMATCH")
        with self.path.open("ab") as stream:
            stream.write(b" ")
        self.assert_refused(reader.upstream_impact(self.path, selection, approval, "before"),
                            "MISMATCH", "PUBLICATION_DIGEST_MISMATCH")
        for payload, reason in (
            (b'{"schema":"first","schema":"jjamtong.method-index.v1"}', "INDEX_INVALID_JSON"),
            (b'{"schema":"jjamtong.method-index.v2"}', "EXPECTED_METHOD_INDEX_V1"),
            (b"[" * 1025, "INDEX_INVALID_JSON"),
        ):
            self.path.write_bytes(payload)
            actual = dict(approval, publicationSha256=file_digest(self.path))
            self.assert_refused(reader.upstream_impact(self.path, selection, actual, "before"), "UNSUPPORTED", reason)
        self.path.write_bytes(b" " * 17)
        with patch.object(reader, "MAX_BYTES", 16):
            self.assert_refused(reader.upstream_impact(self.path, selection, approval, "before"),
                                "UNSUPPORTED", "INDEX_BYTE_LIMIT")
        self.path.unlink()
        os.mkfifo(self.path)
        self.assert_refused(reader.upstream_impact(self.path, selection, approval, "before"),
                            "UNSUPPORTED", "INDEX_EXPECTED_REGULAR_FILE")

    def test_index_and_settings_integrity_have_no_path_output(self):
        selection, approval = self.publish()
        changes = deepcopy(self.index)
        changes["staticEvidence"]["wala"]["calls"][0]["bytecodeIndex"] = 23
        self.path.write_text(json.dumps(changes), encoding="utf-8")
        approval["publicationSha256"] = file_digest(self.path)
        self.assert_refused(reader.upstream_impact(self.path, selection, approval, "before"),
                            "MISMATCH", "INDEX_INTEGRITY_MISMATCH")
        self.index["staticEvidence"]["wala"]["kind"] = "actual-runtime-edge"
        self.assert_refused(self.query(), "UNSUPPORTED", "UNSUPPORTED_WALA_CONFIGURATION")
        self.index["config"]["schema"] = "jjamtong.methods.v2"
        self.assert_refused(self.query(), "UNSUPPORTED", "EXPECTED_METHODS_V1_ANALYSIS")


def publish_java(java, directory, *, nested, after):
    module, package = ("backend/jobs/worker", "synthetic.queue") if nested else ("app", "fixture.release")
    source = directory / ("modules/backend/jobs/worker/src/main/java" if nested else "src")
    selected_name = "accept" if nested else "inspect"
    entry_name = "Dispatch" if nested else "Launch"
    target_class = "Worker" if nested else entry_name
    bridge_class = "Transit" if nested else entry_name
    selected = f"{target_class}.{selected_name}"
    leaf_name = "updated" if after else "original"
    leaf_value = "synthetic.support.Tune.adjust(value)" if nested else "value"
    target_body = f"""
        static int {selected_name}(int value) {{ return {leaf_name}(value); }}
        static int {selected_name}(long value) {{ return 0; }}
        static int {leaf_name}(int value) {{ return {leaf_value}; }}
    """
    bridge_body = f"static int bridge(int value) {{ return {selected}(value); }}"
    entry_body = f"""
        public static void main(String[] args) {{ enqueue(1); decoy(1); }}
        static int enqueue(int value) {{
            return {bridge_class}.bridge(value){f" + {selected}(value)" if after else ""};
        }}
        static int decoy(int value) {{ return {selected}((long) value); }}
    """
    if nested:
        units = {entry_name: entry_body + " static int submit(int value) { return Transit.bridge(value); }",
                 bridge_class: bridge_body, target_class: target_body}
    else:
        units = {entry_name: entry_body + bridge_body + target_body}
    source_files = []
    for owner, body in units.items():
        path = source / (package.replace(".", "/") + "/" + owner + ".java")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"package {package}; public class {owner} {{ {body} }}", encoding="utf-8")
        source_files.append(path)

    classes = directory / "classes"
    classes.mkdir()
    sources = list(source_files)
    if nested:
        lib_source = directory / "lib" / "synthetic" / "support" / "Tune.java"
        lib_source.parent.mkdir(parents=True)
        lib_source.write_text("package synthetic.support; public class Tune {"
                              " public static int adjust(int value) { return value + 1; } }", encoding="utf-8")
        sources.append(lib_source)
    java.run("javac", "-J-XX:ActiveProcessorCount=2", "-J-XX:-UsePerfData", "-proc:none",
             "--release", "21" if nested else "17", "-d", classes, *sources)
    artifact = directory / "application.jar"
    include = package.replace(".", "/")
    with ZipFile(artifact, "w") as jar:
        if nested:
            library = directory / "support.jar"
            with ZipFile(library, "w") as lib:
                lib.write(classes / "synthetic/support/Tune.class", "synthetic/support/Tune.class")
            jar.write(library, "BOOT-INF/lib/support.jar")
        for compiled in sorted((classes / include).glob("*.class")):
            entry = compiled.relative_to(classes).as_posix()
            jar.write(compiled, f"BOOT-INF/classes/{entry}" if nested else entry)
    identity = {"repository": f"example/{entry_name.lower()}", "revision": "same-revision",
                "build": "same-release", "module": module, "artifactSha256": file_digest(artifact)}
    manifest = dict(identity, sourceState="clean",
                    sourceFiles=[{"path": path.relative_to(source).as_posix(), "sha256": file_digest(path)}
                                 for path in source_files])
    metadata = directory / "manifest.json"
    metadata.write_text(json.dumps(manifest), encoding="utf-8")
    output = directory / "merged.json"
    java.run("java", "-XX:ActiveProcessorCount=2", "-XX:-UsePerfData", "-XX:+UseSerialGC", "-Xmx768m",
             "-Djava.io.tmpdir=" + str(directory), "-cp", java.cp, "io.jjamtong.analysis.Main",
             "--source-root", source, "--artifact", artifact, "--metadata", metadata, "--module", module,
             "--include-package", package, "--exclude-package", package + ".internal", "--output", output,
             *(("--artifact-format", "spring-boot", "--entrypoint-policy", "all-included-methods") if nested else
               ("--entrypoint", f"{package}.{entry_name}")))
    analysis = json.loads(output.read_bytes())
    index = create_index(analysis, manifest, artifact, source, "run-after" if after else "run-before")
    path = save_index(index, directory)
    entry = method(module, f"{package}.{entry_name}", "main", "([Ljava/lang/String;)V")
    enqueue = method(module, f"{package}.{entry_name}", "enqueue")
    bridge = method(module, f"{package}.{bridge_class}", "bridge")
    chosen = method(module, f"{package}.{target_class}", selected_name)
    from_enqueue = [enqueue, chosen] if after else [enqueue, bridge, chosen]
    routes = [[bridge, chosen], from_enqueue, [entry, *from_enqueue]]
    if nested:
        routes.append([dict(enqueue, name="submit"), bridge, chosen])
    return index, path, chosen, routes


class Jdk21UpstreamImpactTest(unittest.TestCase):
    def test_real_cli_with_root_and_nested_builds(self):
        home, runtime = java_home(), dependencies()
        if home is None or runtime is None:
            reason = "Requires an offline analyzer classpath and JDK 21"
            if os.environ.get("JJAMTONG_REQUIRE_UPSTREAM_JDK21") == "1":
                self.fail(reason)
            self.skipTest(reason)
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            java = OfflineJava(home, root, runtime[0])
            for nested in (False, True):
                with self.subTest(nested=nested):
                    before = publish_java(java, root / f"{nested}-before", nested=nested, after=False)
                    after = publish_java(java, root / f"{nested}-after", nested=nested, after=True)
                    self.check_cli(root, before, after, nested)

    def check_cli(self, root, before, after, nested):
        old_index, old_path, selected, _ = before
        new_index, new_path, same_selected, _ = after
        self.assertEqual(selected, same_selected)
        self.assertNotEqual(old_index["buildIdentity"]["artifactSha256"], new_index["buildIdentity"]["artifactSha256"])
        self.assertEqual({k: v for k, v in old_index["buildIdentity"].items() if k != "artifactSha256"},
                         {k: v for k, v in new_index["buildIdentity"].items() if k != "artifactSha256"})
        selection = compare_call_targets_from_indexes(old_index, new_index, selected,
                                                      before_ref=ref(old_index), after_ref=ref(new_index))
        self.assertEqual([(selected["class"], "original", "(I)I")], selection["beforeOnly"])
        self.assertEqual([(selected["class"], "updated", "(I)I")], selection["afterOnly"])
        comparison = root / f"comparison-{nested}.json"
        comparison.write_text(json.dumps(selection), encoding="utf-8")
        for side, snapshot in (("before", before), ("after", after)):
            index, path, chosen, routes = snapshot
            allowed = approve(path, index)
            initial_bytes = (path.read_bytes(), comparison.read_bytes())
            code, result = cli(comparison, path, allowed, side)
            status, reasons = ("PARTIAL", ["EXCLUDED_EVIDENCE"]) if nested else ("FOUND", [])
            self.assertEqual((0, status, reasons, "NOT_COLLECTED", chosen),
                             (code, result["status"], result["reasons"], result["observation"], result["selected"]))
            self.assertEqual(len(routes), len(result["paths"]))
            self.assertCountEqual(routes, [record["methods"] for record in result["paths"]])
            provenance = result["provenance"]
            for field in ("buildIdentity", "indexRef", "configSha256", "publicationSha256"):
                self.assertEqual(allowed[field], provenance[field])
            expected_wala = index["staticEvidence"]["wala"]
            self.assertEqual(expected_wala["version"], provenance["analyzer"]["version"])
            self.assertEqual(index["provenance"]["adapterVersion"], provenance["analyzer"]["adapterVersion"])
            for route in result["paths"]:
                for owner, target, hop in zip(route["methods"], route["methods"][1:], route["edges"]):
                    self.assertEqual("wala", hop["analyzer"])
                    self.assertEqual(edge(owner, target, hop["bytecodeIndex"]), expected_wala["calls"][hop["recordIndex"]])
            self.assertEqual(initial_bytes, (path.read_bytes(), comparison.read_bytes()))

        self.check_entrypoints(root / f"entrypoints-{nested}", old_index, selection, nested, before[3])
        allowed = approve(old_path, old_index)
        code, mismatch = cli(comparison, new_path, allowed, "before")
        self.assertEqual((2, {"status": "MISMATCH", "reason": "PUBLICATION_DIGEST_MISMATCH",
                              "observation": "NOT_COLLECTED"}), (code, mismatch))
        # Isolate the semantic build pin from the raw-byte mismatch.
        code, mismatch = cli(comparison, new_path, dict(allowed, publicationSha256=file_digest(new_path)), "before")
        self.assertEqual((2, {"status": "MISMATCH", "reason": "BUILD_IDENTITY_MISMATCH",
                              "observation": "NOT_COLLECTED"}), (code, mismatch))
        if os.geteuid() != 0:
            old_path.chmod(0)
            try:
                code, denied = cli(comparison, old_path, allowed, "before")
                self.assertEqual((2, {"status": "ACCESS_RESTRICTED", "reason": "INDEX_ACCESS_RESTRICTED",
                                      "observation": "NOT_COLLECTED"}), (code, denied))
            finally:
                old_path.chmod(0o600)

    def check_entrypoints(self, directory, index, selection, nested, routes):
        roots = index["staticEvidence"]["wala"]["entrypoints"]
        # Both copies can agree while failing to identify the actual roots.
        wrong_roots = roots[1:] if nested else [dict(roots[0], **{"class": roots[0]["class"] + "Missing"})]
        outside = [dict(roots[0], **{"class": "unlisted.launcher.External"})]
        extra = (("ambiguous", roots, roots, "PARTIAL", "DECLARATION_AMBIGUOUS") if nested else
                 ("unverified", outside, outside, "UNKNOWN", "WALA_ENTRYPOINTS_UNKNOWN"))
        for case, configured, reported, status, reason in (
            extra,
            ("missing", None, None, "UNKNOWN", "WALA_ENTRYPOINTS_UNKNOWN"),
            ("duplicate", roots, [*roots, roots[0]], "UNKNOWN", "WALA_ENTRYPOINTS_UNKNOWN"),
            ("wrong-roots", wrong_roots, wrong_roots, "UNKNOWN", "WALA_ENTRYPOINTS_UNKNOWN"),
            ("conflicting", roots, wrong_roots, "MISMATCH", "WALA_PROVENANCE_MISMATCH"),
        ):
            with self.subTest(entrypoints=case):
                changed = deepcopy(index)
                for copy, entrypoints in ((changed["config"]["tools"]["wala"], configured),
                                          (changed["staticEvidence"]["wala"], reported)):
                    if entrypoints is None:
                        copy.pop("entrypoints")
                    else:
                        copy["entrypoints"] = entrypoints
                if case == "ambiguous":
                    methods = changed["staticEvidence"]["wala"]["methods"]
                    methods.append(deepcopy(next(row for row in methods if row["name"] == "submit")))
                # Repin all digests to exercise the graph contract after approval.
                changed["configSha256"] = digest(changed["config"])
                changed.pop("indexSha256")
                changed["indexSha256"] = digest(changed)
                path = save_index(changed, directory / case)
                comparison = path.with_name("comparison.json")
                comparison.write_text(json.dumps(dict(
                    selection, beforeRef=ref(changed),
                    indexConfigSha256=dict(selection["indexConfigSha256"], before=changed["configSha256"]),
                )), encoding="utf-8")
                code, result = cli(comparison, path, approve(path, changed), "before")
                if case == "ambiguous":
                    self.assertEqual((0, status), (code, result["status"]))
                    self.assertIn(reason, result["reasons"])
                    self.assertCountEqual([route for route in routes if route[0]["name"] != "submit"],
                                          [route["methods"] for route in result["paths"]])
                else:
                    self.assertEqual((2, {"status": status, "reason": reason, "observation": "NOT_COLLECTED"}),
                                     (code, result))


if __name__ == "__main__":
    unittest.main()
