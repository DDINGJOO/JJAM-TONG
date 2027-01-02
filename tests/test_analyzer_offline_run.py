"""Replay #336 with Python stdlib, local JDKs and the supplied dependency JARs.

From the checkout root, with JDK17_HOME, JDK21_HOME and
JJAMTONG_ANALYZER_DEPENDENCIES set:
    python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v
This invokes the released offline CLI and public v1 index, declaration and direct-call CLIs.
Append -k v1_consumer -k offline_call_provenance to replay direct queries and refusals.
Append -k unsupported to replay the input-format regressions alone.
Append -k input_path_types -k read_and_write_denial to check path types and permissions.
Append -k zip_headers -k non_finite to replay the malformed JAR and JSON cases.
Append -k metadata_number_precision to compare offline and existing v1 publications.
Append -k dependency_provenance to replay with a locally built runtime JAR.
Append -k alias to replay the case-insensitive directory and hard-link cases.
On macOS, prefix with JJAMTONG_TEST_OFFLINE_ISOLATION=1 to enforce denied
checkout/cache reads, writes outside the phase allowlist, and network access.
Set JJAMTONG_TEST_OFFLINE_TIMEOUT=1 for the real 60-second JVM deadline case.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile

from experiments.analyzer_offline.prepare_inputs import PROJECTS, build_project, write_project
from jjamtong.analyzers.java.analyze import MAX_OUTPUT, file_sha256
from jjamtong.analyzers.java.build import build_offline_bundle, compile_jar, runtime_jars
from jjamtong.analyzers.java.offline_bundle import prepare_bundle
from jjamtong.tools.method_evidence.evidence import approve_source_display, digest, method_key


ROOT = Path(__file__).resolve().parents[1]
ISOLATED = os.getenv("JJAMTONG_TEST_OFFLINE_ISOLATION") == "1"
REPLAY_TIMEOUT = os.getenv("JJAMTONG_TEST_OFFLINE_TIMEOUT") == "1"
PYTHON = Path(sys.executable).resolve()
PYTHON_FLAGS = ["-I", "-S", "-B"]
SENTINEL = b"previous successful result\n"


@unittest.skipUnless(ISOLATED or REPLAY_TIMEOUT or all(os.getenv(name) for name in
                     ("JDK17_HOME", "JDK21_HOME", "JJAMTONG_ANALYZER_DEPENDENCIES")),
                     "provide both JDK homes and JJAMTONG_ANALYZER_DEPENDENCIES for real-JVM tests")
class OfflineRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jdks = tuple(Path(os.environ[name]).resolve(strict=True) for name in ("JDK17_HOME", "JDK21_HOME"))
        dependency_dir = Path(os.environ["JJAMTONG_ANALYZER_DEPENDENCIES"]).resolve(strict=True)
        cls.dependencies = runtime_jars(dependency_dir)
        temporary = tempfile.TemporaryDirectory(prefix="offline releases ")
        cls.addClassCleanup(temporary.cleanup)
        cls.work = Path(temporary.name).resolve()
        cls.pristine_bundle = cls.work / "approved"
        cls.fingerprint = build_offline_bundle(cls.pristine_bundle, "approved-java-0.2.4-offline.2",
                                               cls.jdks[0], dependency_dir)
        manifest = json.loads((cls.pristine_bundle / "approval.json").read_bytes())
        cls.jar = cls.pristine_bundle / manifest["analyzer"]["file"]
        cls.projects = []
        for spec, jdk in zip(PROJECTS, cls.jdks):
            project = cls.work / spec["module"]
            write_project(project, spec)
            build_project(jdk, project, spec)
            cls.projects.append(project)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="customer ", dir=self.work)
        self.addCleanup(temporary.cleanup)
        self.local = Path(temporary.name)
        self.bundle = self.local / "approved files"
        shutil.copytree(self.pristine_bundle, self.bundle)
        self.output_dir = self.local / "results"
        self.output_dir.mkdir()
        self.output = self.output_dir / "methods.json"
        self.output.write_bytes(SENTINEL)
        self.store = self.local / "consumer index"
        self.store.mkdir()

    def run_cli(self, *, spec=PROJECTS[0], index=0, project=None, launcher=(),
                overrides=None, omit=(), extra=(), before=None):
        project = project or self.projects[index]
        args = {"approval-sha256": self.fingerprint, "java-home": self.jdks[index],
                "input-root": project, "source-root": spec["source"], "artifact": spec["artifact"],
                "metadata": "metadata.json", "output-dir": self.output_dir, "output": self.output.name,
                "module": spec["module"], "include-package": spec["package"], "entrypoint": spec["entrypoint"]}
        args.update(overrides or {})
        cli = [word for key, value in args.items() if key not in omit for word in ("--" + key, str(value))]
        command = [*launcher, str(PYTHON), *PYTHON_FLAGS, str(self.bundle / "analyze.py"), "--offline", *cli, *extra]
        env = {"HOME": str(self.local), "TMPDIR": str(self.local), "PATH": "",
               "JAVA_TOOL_OPTIONS": "-XX:DeliberatelyInvalidOption", "JDK_JAVA_OPTIONS": "-not-a-java-option",
               "_JAVA_OPTIONS": "-XX:AlsoInvalid", "CLASSPATH": str(project)}
        result = subprocess.run(command, cwd=self.output_dir, env=env, text=True,
                                capture_output=True, timeout=75)
        if before is not None:
            self.assertEqual(self.output.read_bytes(), before)
            self.assertEqual(set(self.output_dir.iterdir()), {self.output})
        self.assertNotIn("CUSTOMER_CODE_RAN", result.stdout + result.stderr)
        self.assertTrue(result.stdout, result.stderr)
        return result, json.loads(result.stdout)

    def assert_rejected(self, status, reason, *, code, **kwargs):
        process, report = self.run_cli(before=SENTINEL, **kwargs)
        self.assertEqual(process.returncode, code, process.stderr)
        self.assertEqual(report["status"], status, report)
        self.assertIn(reason, report["reason"])
        return process

    def rewrite_artifact(self, project, spec, entries):
        artifact = project / spec["artifact"]
        with zipfile.ZipFile(artifact, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for entry, payload in entries.items():
                archive.writestr(entry, payload)
        with zipfile.ZipFile(artifact) as archive:
            self.assertIsNone(archive.testzip())
        self.update_artifact_fingerprint(project, artifact)

    def update_artifact_fingerprint(self, project, artifact):
        path = project / "metadata.json"
        metadata = json.loads(path.read_bytes())
        metadata["artifactSha256"] = file_sha256(artifact)
        path.write_text(json.dumps(metadata), encoding="utf-8")

    def consumer_cli(self, action, run_id, **options):
        args = {"store": self.store, "run-id": run_id, **options}
        cli = [word for key, value in args.items() for word in ("--" + key, str(value))]
        return subprocess.run([str(PYTHON), "-B", "-m", "jjamtong.tools.method_evidence", action, *cli],
                              cwd=ROOT, capture_output=True, text=True, timeout=15)

    def index_result(self, path, project, spec, run_id):
        return self.consumer_cli("index", run_id, analysis=path, manifest=project / "metadata.json",
                                 artifact=project / spec["artifact"], sources=project / spec["source"])

    def lookup(self, run_id, key):
        process = self.consumer_cli("declaration", run_id,
                                    **dict(zip(("module", "class-name", "name", "descriptor"), key)))
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(process.stdout)

    def assert_consumer_match(self, path, project, spec, key):
        run_id = "restricted-" + spec["module"]
        process = self.index_result(path, project, spec, run_id)
        self.assertEqual(process.returncode, 0, process.stderr)
        published = json.loads(process.stdout)
        self.assertEqual(published["stored"], run_id + ".json")
        self.assertTrue((self.store / published["stored"]).is_file())
        declaration = self.lookup(run_id, key)
        self.assertEqual(declaration["indexSha256"], published["indexSha256"])
        self.assertEqual(declaration["method"], list(key))
        self.assertEqual(declaration["status"], "MATCHED")
        self.assertEqual((declaration["javaparser"], declaration["wala"]), ("WITH_BODY", "WITH_BODY"))
        return declaration

    def static_call_approval(self, index, project, spec):
        approval = {field: index[field] for field in ("buildIdentity", "analysisRunId", "indexSha256")}
        approval["sourceDisplay"] = approve_source_display(index, project / spec["source"], sorted(spec["files"]))
        return approval

    def static_call_cli(self, index, approval, spec):
        command = [str(PYTHON), "-B", "-m", "jjamtong.tools.method_evidence.static_call_map",
                   "--approval", json.dumps(approval), "--method", spec["module"], spec["entrypoint"],
                   "main", "([Ljava/lang/String;)V"]
        return subprocess.run(command, cwd=ROOT, input=json.dumps(index), capture_output=True, text=True,
                              env={"PATH": ""}, timeout=15)

    def assert_direct_calls(self, project, spec, key):
        index = json.loads((self.store / f"restricted-{spec['module']}.json").read_bytes())
        approval = self.static_call_approval(index, project, spec)
        process = self.static_call_cli(index, approval, spec)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        result = json.loads(process.stdout)
        self.assertEqual(result["status"], "PARTIAL", result)
        self.assertIn("EXCLUDED_CALL", result["reasons"])
        if spec["gap"] == "reflection-target-not-inferred":
            self.assertIn("UNRESOLVED_CALL_OR_DECLARATION", result["reasons"])
        self.assertEqual(result["observation"], "NOT_COLLECTED")
        self.assertEqual(method_key(result["entry"]), key)
        self.assertEqual(result["entryDeclaration"]["status"], "MATCHED")
        self.assertEqual(len(result["calls"]), 1, result)
        call, = result["calls"]
        self.assertEqual(method_key(call["target"]), (spec["module"], *spec["target"]))
        self.assertEqual(call["kind"], "declared-call")
        self.assertEqual(call["callSite"]["status"], "MATCHED")
        self.assertEqual(call["declaration"]["source"], spec["declaration"])
        provenance = result["provenance"]
        self.assertEqual(provenance["analyzer"], "javaparser")
        self.assertEqual(provenance["adapterVersion"], index["provenance"]["adapterVersion"])
        self.assertEqual(provenance["sourceTreeSha256"], index["input"]["sourceTreeSha256"])
        self.assertEqual({field: provenance[field] for field in ("buildIdentity", "analysisRunId", "indexSha256")},
                         {field: approval[field] for field in ("buildIdentity", "analysisRunId", "indexSha256")})

    def assert_v1_consumer(self, path, project, spec, approval):
        result = json.loads(path.read_bytes())
        self.assertEqual((result["schema"], result["status"]),
                         ("jjamtong.methods.v1", "complete-with-limitations"))
        self.assertLessEqual(path.stat().st_size, MAX_OUTPUT)
        archive = project / spec["artifact"]
        target = (spec["module"], *spec["target"])
        key = (spec["module"], spec["entrypoint"], "main", "([Ljava/lang/String;)V")
        for name, tool in result["tools"].items():
            with self.subTest(adapter=name):
                self.assertTrue(tool["version"])
                self.assertIn(target, list(map(method_key, tool["methods"])))
                edge = next(call for call in tool["calls"]
                            if method_key(call["caller"]) == key and method_key(call["target"]) == target)
                self.assertEqual(edge["kind"], {"wala": "possible-call", "javaparser": "declared-call"}[name])
                self.assertTrue(any(item["reason"] == spec["gap"] for item in tool["unresolved"]))
        self.assertEqual(next(row["source"] for row in result["tools"]["javaparser"]["methods"]
                              if method_key(row) == target), spec["declaration"])
        self.assertEqual(list(map(method_key, result["tools"]["wala"]["entrypoints"])), [key])
        self.assertEqual(result["input"]["artifactSha256"], file_sha256(archive))
        self.assertEqual(result["input"]["metadataInputSha256"], file_sha256(project / "metadata.json"))
        self.assertEqual(result["input"]["configSha256"], digest(result["provenance"]["offlineConfig"]))
        release = result["provenance"]["offlineApproval"]
        manifest = json.loads((self.bundle / "approval.json").read_bytes())
        self.assertEqual(release, {"release": manifest["release"], "manifestSha256": approval,
                                  "launcherSha256": file_sha256(self.bundle / "analyze.py"),
                                  "analyzerSha256": file_sha256(self.bundle / manifest["analyzer"]["file"])})
        self.assertEqual(result["provenance"]["adapterVersion"], "0.2.4-offline.2")
        self.assertEqual(result["provenance"]["dependencyMode"], "offline-supplied-runtime-jars")
        self.assert_consumer_match(path, project, spec, target)
        self.assert_direct_calls(project, spec, key)
        return result

    def test_two_external_projects_and_existing_v1_consumer(self):
        # Extra JAR's manifest is intentionally incompatible with the bundle policy.
        # Success proves the launcher ignores unlisted neighbors instead of validating/loading them.
        with zipfile.ZipFile(self.bundle / "aaa-unlisted.jar", "w") as archive:
            archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nClass-Path: unexpected.jar\n")
            with zipfile.ZipFile(self.jar) as approved:
                archive.writestr("io/jjamtong/analysis/Main.class", approved.read("io/jjamtong/analysis/Main.class"))
        for n, (spec, project) in enumerate(zip(PROJECTS, self.projects)):
            with self.subTest(project=spec["module"]):
                process, report = self.run_cli(spec=spec, index=n)
                self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
                self.assertEqual(report["status"], "partial")
                result = self.assert_v1_consumer(self.output, project, spec, self.fingerprint)
                self.assertEqual(result["provenance"]["javaVersion"].split(".")[0], ["17", "21"][n])

    def test_direct_cli_rejects_invalid_offline_call_provenance(self):
        spec, project = PROJECTS[0], self.projects[0]
        process, _ = self.run_cli()
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        target = (spec["module"], *spec["target"])
        self.assert_consumer_match(self.output, project, spec, target)
        index = json.loads((self.store / "restricted-parcel.json").read_bytes())
        approval = self.static_call_approval(index, project, spec)
        missing = object()
        cases = (
            (("provenance", "dependencyMode"), missing, "UNKNOWN"),
            (("provenance", "dependencyMode"), "unrecognized-runtime", "UNKNOWN"),
            (("provenance", "dependencyMode"), "published-Maven-Central-binaries", "UNKNOWN"),
            (("provenance", "adapterVersion"), "0.2.4", "UNKNOWN"),
            (("provenance", "javaVersion"), "25.0.1", "UNKNOWN"),
            (("provenance", "maximumBytecodeRelease"), 21, "UNKNOWN"),
            (("staticEvidence", "javaparser", "languageLevel"), "JAVA_21", "UNKNOWN"),
            (("input", "classInputSha256"), "1" * 64, "UNKNOWN"),
            (("input", "dependencyArtifacts"), [], "UNKNOWN"),
            (("provenance", "offlineApproval"), missing, "UNKNOWN"),
            (("provenance", "offlineApproval"), [], "UNSUPPORTED"),
            (("provenance", "offlineApproval", "release"), " ", "UNKNOWN"),
            (("provenance", "offlineApproval", "manifestSha256"), "unverified", "UNKNOWN"),
            (("provenance", "offlineApproval", "analyzerSha256"), missing, "UNKNOWN"),
            (("input", "configSha256"), missing, "UNKNOWN"),
            (("input", "configSha256"), "1" * 64, "UNKNOWN"),
            (("provenance", "offlineConfig"), missing, "UNKNOWN"),
            (("provenance", "offlineConfig", "artifactFormat"), "spring-boot", "UNKNOWN"),
            (("provenance", "offlineConfig", "scope"), {"includePackage": "alternate"}, "UNKNOWN"),
            (("provenance", "offlineConfig", "entrypoint"), "dispatch.Other", "UNKNOWN"),
        )
        for path, value, status in cases:
            with self.subTest(path=path, value="missing" if value is missing else value):
                candidate = deepcopy(index)
                record = candidate
                for field in path[:-1]:
                    record = record[field]
                if value is missing:
                    del record[path[-1]]
                else:
                    record[path[-1]] = value
                if len(path) == 3 and path[:2] == ("provenance", "offlineConfig"):
                    candidate["input"]["configSha256"] = digest(record)
                if path == ("provenance", "adapterVersion"):
                    candidate["config"]["adapter"] = value
                    candidate["configSha256"] = digest(candidate["config"])
                # Pin each altered document so a digest mismatch cannot mask invalid provenance.
                candidate.pop("indexSha256")
                pin = candidate["indexSha256"] = digest(candidate)
                altered_approval = dict(approval, indexSha256=pin,
                                        sourceDisplay=dict(approval["sourceDisplay"], indexSha256=pin))
                process = self.static_call_cli(candidate, altered_approval, spec)
                self.assertEqual(process.returncode, 2, process.stderr + process.stdout)
                self.assertEqual(json.loads(process.stdout), {"status": status, "reason": "INVALID_INDEX_PROVENANCE",
                                                              "observation": "NOT_COLLECTED"})

        index["provenance"]["offlineApproval"]["release"] = "different-approved-release"
        index.pop("indexSha256")
        index["indexSha256"] = digest(index)
        process = self.static_call_cli(index, approval, spec)
        self.assertEqual(process.returncode, 2, process.stderr + process.stdout)
        self.assertEqual(json.loads(process.stdout), {"status": "MISMATCH", "reason": "INDEX_DIGEST_MISMATCH",
                                                      "observation": "NOT_COLLECTED"})

    def test_dependency_provenance_for_a_locally_built_runtime_jar(self):
        dependencies = self.local / "supplier dependencies"
        dependencies.mkdir()
        for dependency in self.dependencies:
            shutil.copyfile(dependency, dependencies / dependency.name)
        source = self.local / "SupplierMarker.java"
        source.write_text("package local.release; public final class SupplierMarker {}\n", encoding="utf-8")
        local_jar = compile_jar(self.jdks[0], (), self.local, self.local / "local-runtime", [source])
        shutil.copyfile(local_jar, dependencies / local_jar.name)
        self.bundle = self.local / "supplier bundle"
        fingerprint = build_offline_bundle(self.bundle, "supplier-release", self.jdks[0], dependencies)
        manifest = json.loads((self.bundle / "approval.json").read_bytes())
        self.assertIn({"file": local_jar.name, "sha256": file_sha256(local_jar)}, manifest["dependencies"])

        for index, (spec, project) in enumerate(zip(PROJECTS, self.projects)):
            with self.subTest(module=spec["module"]):
                process, report = self.run_cli(spec=spec, index=index, overrides={"approval-sha256": fingerprint})
                self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
                self.assertEqual(report["status"], "partial")
                analysis = self.assert_v1_consumer(self.output, project, spec, fingerprint)
                stored = json.loads((self.store / f"restricted-{spec['module']}.json").read_bytes())
                self.assertEqual(stored["provenance"], analysis["provenance"])

    def test_consumer_rejects_a_changed_source_tree(self):
        spec = PROJECTS[0]
        project = self.local / "customer project"
        shutil.copytree(self.projects[0], project)
        process, report = self.run_cli(project=project)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report["status"], "partial")
        target = (spec["module"], *spec["target"])
        previous = self.assert_consumer_match(self.output, project, spec, target)
        with (project / spec["source"] / spec["declaration"]).open("a", encoding="utf-8") as stream:
            stream.write("\n// Changed after analysis.\n")
        process = self.index_result(self.output, project, spec, "changed-source")
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("Analysis source bytes mismatch", process.stderr)
        self.assertEqual({file.name for file in self.store.iterdir()}, {"restricted-parcel.json"})
        self.assertEqual(self.lookup("restricted-parcel", target), previous)

    def test_resolution_gaps_are_published_without_resolved_edges(self):
        spec = dict(PROJECTS[1], files={
            "ocean/signal/Launch.java": """package ocean.signal;
public final class Launch {
    static class Cli {
        public static void main(String[] args) throws Exception { Class.forName(args[0]); }
    }
}
""",
        })
        project = self.local / "reflection only"
        write_project(project, spec)
        build_project(self.jdks[1], project, spec)
        process, report = self.run_cli(spec=spec, index=1, project=project)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report, {"status": "partial", "output": self.output.name})
        result = json.loads(self.output.read_bytes())
        key = (spec["module"], spec["entrypoint"], "main", "([Ljava/lang/String;)V")
        self.assertEqual(set(result["tools"]), {"javaparser", "wala"})
        for name, tool in result["tools"].items():
            with self.subTest(adapter=name):
                self.assertIn(key, list(map(method_key, tool["methods"])))
                self.assertEqual(tool["calls"], [])
                self.assertTrue(any(gap["reason"] == "reflection-target-not-inferred"
                                    and method_key(gap["caller"]) == key for gap in tool["unresolved"]))
        declaration = self.assert_consumer_match(self.output, project, spec, key)
        for diagnostics in declaration["callDiagnostics"].values():
            self.assertTrue(any(site["reason"] == "reflection-target-not-inferred"
                                for site in diagnostics["unresolved"]["sites"]))
        index = json.loads((self.store / "restricted-signals.json").read_bytes())
        approval = self.static_call_approval(index, project, spec)
        process = self.static_call_cli(index, approval, spec)
        self.assertEqual(process.returncode, 2, process.stderr + process.stdout)
        self.assertEqual(json.loads(process.stdout), {"status": "UNKNOWN",
                                                      "reason": "JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE",
                                                      "observation": "NOT_COLLECTED"})

    def test_empty_call_evidence_without_gaps_is_not_a_success(self):
        spec = dict(PROJECTS[0], files={
            "dispatch/entry/Terminal.java": """package dispatch.entry;
public final class Terminal { public static void main(String[] args) {} }
""",
        })
        project = self.local / "no calls"
        write_project(project, spec)
        build_project(self.jdks[0], project, spec)
        self.assert_rejected("failed", "no included calls or resolution gaps", code=1, project=project)

    def test_stored_class_entries_and_gap_free_result_reach_v1_consumer(self):
        files = dict(PROJECTS[0]["files"])
        files["dispatch/entry/Terminal.java"] = """package dispatch.entry;
import dispatch.ops.Rate;
public final class Terminal {
    static { System.err.println("CUSTOMER_CODE_RAN"); }
    public static void main(String[] args) {
        System.err.println("CUSTOMER_CODE_RAN");
        Rate.compute(args.length);
    }
}
"""
        spec = dict(PROJECTS[0], files=files)
        project = self.local / "stored classes"
        write_project(project, spec)
        build_project(self.jdks[0], project, spec)
        jar = project / spec["artifact"]
        repacked = project / "repacked.jar"
        with zipfile.ZipFile(jar) as original, zipfile.ZipFile(repacked, "w", compression=zipfile.ZIP_STORED) as archive:
            for entry in original.infolist():
                archive.writestr(entry.filename, original.read(entry))
        repacked.replace(jar)
        path = project / "metadata.json"
        metadata = json.loads(path.read_bytes())
        metadata["artifactSha256"] = file_sha256(jar)
        path.write_text(json.dumps(metadata), encoding="utf-8")

        process, report = self.run_cli(project=project)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report, {"status": "complete-with-limitations", "output": self.output.name})
        result = json.loads(self.output.read_bytes())
        for tool in result["tools"].values():
            self.assertEqual(tool["unresolved"], [])
        self.assert_consumer_match(self.output, project, spec, (spec["module"], *spec["target"]))

    def test_unsupported_zip_compression_is_rejected_before_java(self):
        project = self.local / "repacked customer"
        shutil.copytree(self.projects[0], project)
        with zipfile.ZipFile(project / PROJECTS[0]["artifact"]) as original:
            for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
                for resource_only in (False, True):
                    with self.subTest(method=method, resource_only=resource_only):
                        with zipfile.ZipFile(project / "repacked.jar", "w") as repacked:
                            for entry in original.infolist():
                                compression = entry.compress_type if resource_only else method
                                repacked.writestr(entry.filename, original.read(entry), compress_type=compression)
                            if resource_only:
                                repacked.writestr("assets/sample.txt", b"resource", compress_type=method)
                        process = self.assert_rejected("unsupported", "JAR compression", code=4, project=project,
                                                       overrides={"artifact": "repacked.jar"})
                        self.assertEqual(process.stderr, "")

    def test_unsupported_jar_entry_name_encoding_preserves_previous_result(self):
        def rename_resource(project, artifact, raw_archive, placeholder, raw_name):
            self.assertEqual(len(raw_name), len(placeholder))
            artifact.write_bytes(raw_archive.replace(placeholder, raw_name))
            with zipfile.ZipFile(artifact) as archive:
                entry = archive.getinfo(raw_name.decode("cp437"))
                self.assertFalse(entry.flag_bits & 0x800)
                self.assertIsNone(archive.testzip())
            self.update_artifact_fingerprint(project, artifact)

        names = [(b"resources/caf\xc3\xa9.txt", b"resources/caf\x82s.txt"),
                 (b"assets/\xe2\x82\xac/data.json", b"assets/\xff\x9c\x91/data.json")]
        for index, (spec, (utf8, legacy)) in enumerate(zip(PROJECTS, names)):
            with self.subTest(module=spec["module"]):
                project = self.local / spec["module"]
                shutil.copytree(self.projects[index], project)
                artifact = project / spec["artifact"]
                placeholder = b"_" * len(utf8)
                with zipfile.ZipFile(artifact, "a") as archive:
                    # ASCII makes zipfile leave the UTF-8 flag clear in both headers.
                    archive.writestr(placeholder.decode("ascii"), b"synthetic resource")
                raw = artifact.read_bytes()
                self.assertEqual(raw.count(placeholder), 2)
                rename_resource(project, artifact, raw, placeholder, utf8)
                process, report = self.run_cli(spec=spec, index=index, project=project)
                self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
                self.assertEqual(report["status"], "partial")
                self.assert_v1_consumer(self.output, project, spec, self.fingerprint)
                previous = self.output.read_bytes()

                rename_resource(project, artifact, raw, placeholder, legacy)
                process, report = self.run_cli(spec=spec, index=index, project=project, before=previous)
                self.assertEqual(process.returncode, 4, process.stderr + process.stdout)
                self.assertEqual(report["status"], "unsupported")
                self.assertIn("JAR entry name encoding", report["reason"])
                self.assertEqual(process.stderr, "")

    def test_unsupported_jar_entry_comment_encoding(self):
        for index, spec in enumerate(PROJECTS):
            with self.subTest(module=spec["module"]):
                project = self.local / spec["module"]
                shutil.copytree(self.projects[index], project)
                artifact = project / spec["artifact"]
                with zipfile.ZipFile(artifact, "a") as archive:
                    resource = zipfile.ZipInfo("metadata/région.txt")
                    resource.comment = b"legacy \x82 comment"
                    archive.writestr(resource, b"synthetic resource")
                with zipfile.ZipFile(artifact) as archive:
                    self.assertIsNone(archive.testzip())
                self.update_artifact_fingerprint(project, artifact)
                process = self.assert_rejected("unsupported", "entry comment encoding", code=4,
                                               spec=spec, index=index, project=project)
                self.assertEqual(process.stderr, "")

    def test_unsupported_zip_headers_preserve_previous_result(self):
        for index, spec in enumerate(PROJECTS):
            project = self.local / spec["module"]
            shutil.copytree(self.projects[index], project)
            artifact = project / spec["artifact"]
            process, report = self.run_cli(spec=spec, index=index, project=project)
            self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
            self.assertEqual(report["status"], "partial")
            previous = self.output.read_bytes()
            with zipfile.ZipFile(artifact) as archive:
                entry = next(item for item in archive.infolist() if item.filename.endswith(".class"))
            raw = artifact.read_bytes()
            local = entry.header_offset
            central = raw.rindex(entry.filename.encode("ascii")) - 46
            self.assertEqual(raw[local:local + 4], b"PK\x03\x04")
            self.assertEqual(raw[central:central + 4], b"PK\x01\x02")

            for header, offset, flag_offset, name_offset in (
                ("local", local, 6, 30),
                ("central", central, 8, 46),
            ):
                for damage in ("name", "signature"):
                    with self.subTest(module=spec["module"], header=header, damage=damage):
                        modified = bytearray(raw)
                        if damage == "name":
                            flags, = struct.unpack_from("<H", modified, offset + flag_offset)
                            struct.pack_into("<H", modified, offset + flag_offset, flags | 0x800)
                            modified[offset + name_offset] = 0xFF
                        else:
                            modified[offset] = 0
                        artifact.write_bytes(modified)
                        self.update_artifact_fingerprint(project, artifact)
                        process, report = self.run_cli(spec=spec, index=index, project=project, before=previous)
                        self.assertEqual(process.returncode, 4, process.stderr + process.stdout)
                        self.assertEqual(report["status"], "unsupported")
                        if damage == "name":
                            self.assertIn("JAR entry name encoding", report["reason"])
                        self.assertEqual(process.stderr, "")

    def test_duplicate_archive_entries_are_unsupported(self):
        for index, spec in enumerate(PROJECTS):
            with self.subTest(module=spec["module"]):
                project = self.local / spec["module"]
                shutil.copytree(self.projects[index], project)
                with zipfile.ZipFile(project / spec["artifact"], "a") as archive:
                    if index == 0:
                        name = next(entry.filename for entry in archive.infolist() if entry.filename.endswith(".class"))
                    else:
                        name = "assets/readme.txt"
                        archive.writestr(name, b"synthetic resource")
                    with warnings.catch_warnings():
                        warnings.filterwarnings("ignore", message="Duplicate name:", category=UserWarning)
                        archive.writestr(name, archive.read(name))
                process = self.assert_rejected("unsupported", "duplicate", code=4,
                                               spec=spec, index=index, project=project)
                self.assertEqual(process.stderr, "")

    def test_damaged_class_streams_are_unsupported(self):
        spec = PROJECTS[0]
        wide_class = "dispatch/ops/ArchivePadding"
        files = dict(spec["files"])
        padding = "a" * 8192
        files[wide_class + ".java"] = (
            f'package dispatch.ops; class ArchivePadding {{ static final String TEXT = "{padding}"; }}\n'
        )
        project = self.local / "damaged archive"
        write_project(project, dict(spec, files=files))
        build_project(self.jdks[0], project, spec)
        artifact = project / spec["artifact"]
        name = wide_class + ".class"
        with zipfile.ZipFile(artifact) as original:
            entries = {entry.filename: original.read(entry) for entry in original.infolist()}
        self.assertGreater(len(entries[name]), 8192)

        for compression in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
            with self.subTest(compression=compression):
                # Keep the ZIP structure intact and damage its class member's data.
                # The stored case crosses zipfile's initial read buffer before the CRC mismatch.
                with zipfile.ZipFile(artifact, "w", compression=compression) as archive:
                    for filename, payload in entries.items():
                        archive.writestr(filename, payload)
                    offset = archive.getinfo(name).header_offset
                raw = bytearray(artifact.read_bytes())
                name_length, extra_length = struct.unpack_from("<HH", raw, offset + 26)
                data = offset + 30 + name_length + extra_length
                if compression == zipfile.ZIP_DEFLATED:
                    raw[data] = 0b00000111  # The initial DEFLATE block type is reserved.
                else:
                    raw[data + len(entries[name]) - 1] ^= 1
                artifact.write_bytes(raw)
                process = self.assert_rejected("unsupported", "unsupported JAR archive", code=4, project=project)
                self.assertEqual(process.stderr, "")

    def test_crc_valid_but_malformed_classes_are_unsupported(self):
        for index, spec in enumerate(PROJECTS):
            with self.subTest(project=spec["module"]):
                project = self.local / spec["module"]
                shutil.copytree(self.projects[index], project)
                artifact = project / spec["artifact"]
                process, report = self.run_cli(spec=spec, index=index, project=project)
                self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
                self.assertEqual(report["status"], "partial")
                key = (spec["module"], *spec["target"])
                previous = self.output.read_bytes()
                declaration = self.assert_consumer_match(self.output, project, spec, key)
                with zipfile.ZipFile(artifact) as archive:
                    entries = {entry.filename: archive.read(entry) for entry in archive.infolist()}
                main = spec["entrypoint"].replace(".", "/") + ".class"
                unreachable = "separate/library/Unused.class"
                variants = (
                    (main, entries[main][:8]),
                    (unreachable, entries[main][:8]),
                    (main, entries[main][:-1]),
                    (main, entries[main] + b"\0"),
                    (unreachable, entries[main]),  # Complete class, wrong internal name for this entry.
                )
                for entry, payload in variants:
                    with self.subTest(entry=entry, length=len(payload)):
                        self.output.write_bytes(previous)
                        self.rewrite_artifact(project, spec, {**entries, entry: payload})
                        process, report = self.run_cli(spec=spec, index=index, project=project, before=previous)
                        self.assertEqual(process.returncode, 4, process.stderr + process.stdout)
                        self.assertEqual(report["status"], "unsupported", report)
                        self.assertIn("unsupported Java analysis input", report["reason"])
                        self.assertIn("customer class file", process.stderr)
                self.assertEqual(self.lookup("restricted-" + spec["module"], key), declaration)

    def test_malformed_bytecode_is_unsupported_in_an_excluded_class(self):
        spec = PROJECTS[1]
        project = self.local / "unused class"
        shutil.copytree(self.projects[1], project)
        artifact = project / spec["artifact"]
        name = "ocean/signal/spare/Cabinet.class"
        scope = ("--exclude-package", "ocean.signal.spare")
        process, report = self.run_cli(spec=spec, index=1, project=project, extra=scope)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(report["status"], "partial")
        previous = self.output.read_bytes()
        key = (spec["module"], *spec["target"])
        declaration = self.assert_consumer_match(self.output, project, spec, key)
        with zipfile.ZipFile(artifact) as archive:
            entries = {entry.filename: archive.read(entry) for entry in archive.infolist()}
        # Cabinet.slots returns 3 (iconst_3, ireturn). Keep the Code attribute
        # length and ZIP checksums valid for every mutation.
        header = struct.pack(">HHI", 1, 0, 2)
        code = header + b"\x06\xac"
        self.assertEqual(entries[name].count(code), 1)
        variants = {
            "zero code length": struct.pack(">HHI", 1, 0, 0) + code[-2:],
            "reserved opcode": header + b"\xcb\xac",
            "truncated operand": header + b"\xa7\xac",
            "local outside the frame": header + b"\x1a\xac",
        }
        for description, replacement in variants.items():
            with self.subTest(description=description):
                self.output.write_bytes(previous)
                damaged = entries[name].replace(code, replacement)
                self.rewrite_artifact(project, spec, {**entries, name: damaged})
                process, report = self.run_cli(spec=spec, index=1, project=project, extra=scope, before=previous)
                self.assertEqual(process.returncode, 4, process.stderr + process.stdout)
                self.assertEqual(report["status"], "unsupported")
                self.assertIn("invalid customer class file structure", process.stderr)
        self.assertEqual(self.lookup("restricted-" + spec["module"], key), declaration)

    def test_unsupported_instruction_operands_outside_included_package(self):
        # javac emits both switch forms, a wide local index, a constant-pool type,
        # and an exception range in a class neither adapter needs for the result.
        source = """package envelope.format;
final class Table {
    static int branch(int value) { return value == 0 ? 4 : 5; }
    static int dense(int i) { return switch (i) { case 0 -> 1; case 1 -> 2; case 2 -> 3; default -> 4; }; }
    static int sparse(int i) { return switch (i) { case 10 -> 1; case 100 -> 2; default -> 3; }; }
    static int[][] allocate() { return new int[1][2]; }
    static long dispatch(java.util.function.LongUnaryOperator f, long n) { return f.applyAsLong(n); }
    static int divide(int divisor) {
        try { return 10 / divisor; } catch (ArithmeticException ignored) { return -1; }
    }
    static int wide() {
""" + "\n".join(f"        int v{i} = 0;" for i in range(257)) + "\n        return v256;\n    }\n}\n"
        spec = dict(PROJECTS[0], files={**PROJECTS[0]["files"], "envelope/format/Table.java": source})
        project = self.local / "mixed instruction encodings"
        write_project(project, spec)
        build_project(self.jdks[0], project, spec)
        process, report = self.run_cli(project=project)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(report["status"], "partial")
        previous = self.output.read_bytes()
        name = "envelope/format/Table.class"
        with zipfile.ZipFile(project / spec["artifact"]) as archive:
            entries = {entry.filename: archive.read(entry) for entry in archive.infolist()}
        variants = (
            ("branch into an operand", rb"\x1a\x9a\x00\x07\x07\xa7", 3, b"\x02"),
            ("reversed tableswitch range", rb"\x1a\xaa\x00\x00.{4}\x00\x00\x00\x00\x00\x00\x00\x02", 12, b"\xff" * 4),
            ("unordered lookupswitch keys", rb"\x1a\xab\x00\x00.{4}\x00\x00\x00\x02\x00\x00\x00\x0a.{4}\x00\x00\x00\x64", 23, b"\x0a"),
            ("missing constant-pool index", rb"\x04\x05\xc5.{2}\x02\xb0", 3, b"\x00\x00"),
            ("too many array dimensions", rb"\x04\x05\xc5.{2}\x02\xb0", 5, b"\x03"),
            ("wrong interface argument count", rb"\x2a\x1f\xb9.{2}\x03\x00\xad", 5, b"\x02"),
            ("exception entry into an operand", rb"\x10\x0a\x1a\x6c\xac\x4c\x02\xac\x00\x01\x00\x00\x00\x04\x00\x05", 15, b"\x01"),
            ("invalid wide instruction", rb"\xc4\x36\x01\x00\xc4\x15\x01\x00\xac", 1, b"\xac"),
        )
        for description, pattern, offset, replacement in variants:
            with self.subTest(description=description):
                original = entries[name]
                matches = list(re.finditer(pattern, original, re.DOTALL))
                self.assertEqual(len(matches), 1)
                start = matches[0].start() + offset
                damaged = original[:start] + replacement + original[start + len(replacement):]
                self.rewrite_artifact(project, spec, {**entries, name: damaged})
                self.output.write_bytes(previous)
                process, report = self.run_cli(project=project, before=previous)
                self.assertEqual(process.returncode, 4, process.stderr + process.stdout)
                self.assertEqual(report["status"], "unsupported")
                self.assertIn("invalid customer class file structure", process.stderr)

    def test_unsupported_source_format_preserves_previous_result(self):
        spec = PROJECTS[1]
        project = self.local / "invalid source"
        shutil.copytree(self.projects[1], project)
        (project / spec["source"] / spec["declaration"]).write_text("package ocean.signal; class Launch {", encoding="utf-8")
        process = self.assert_rejected("unsupported", "unsupported Java analysis input", code=4,
                                       spec=spec, index=1, project=project)
        self.assertIn("JavaParser source parse failed", process.stderr)

    def test_unsupported_input_path_types_preserve_previous_result(self):
        spec = PROJECTS[0]
        project = self.projects[0]
        process, report = self.run_cli()
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report["status"], "partial")
        previous = self.output.read_bytes()
        regular = self.local / "regular file"
        regular.touch()

        for option, path in (
            ("source-root", "metadata.json"),
            ("metadata", spec["source"]),
            ("artifact", Path(spec["artifact"]).parent),
            ("source-root", "metadata.json/nested"),
            ("artifact", "metadata.json/nested.jar"),
            ("metadata", Path(spec["artifact"]) / "nested.json"),
            ("input-root", project / "metadata.json"),
            ("input-root", regular / "nested"),
            ("java-home", regular),
            ("output-dir", regular),
        ):
            with self.subTest(option=option, path=path):
                process, report = self.run_cli(overrides={option: path}, before=previous)
                self.assertEqual(process.returncode, 4, process.stderr + process.stdout)
                self.assertEqual(report["status"], "unsupported")
                self.assertIn("must be", report["reason"])
                self.assertEqual(process.stderr, "")

    def test_unsupported_metadata_formats_preserve_previous_result(self):
        project = self.local / "invalid metadata"
        shutil.copytree(self.projects[1], project)
        for payload in (b"[]", b"null", b'"synthetic"', b'{"build":', b'{"build":"\xff"}', b'{"build": NaN}'):
            with self.subTest(metadata=payload):
                (project / "metadata.json").write_bytes(payload)
                process = self.assert_rejected("unsupported", "metadata", code=4,
                                               spec=PROJECTS[1], index=1, project=project)
                self.assertEqual(process.stderr, "")

    def test_metadata_number_precision_matches_existing_v1(self):
        spec = PROJECTS[1]
        project = self.local / "precise metadata"
        shutil.copytree(self.projects[1], project)
        path = project / "metadata.json"
        # Use literal numeric tokens so the fixture itself cannot round the values.
        wide_decimal = b"0." + b"1234567890" * 130
        wide_integer = b"9876543210" * 130
        payload = path.read_bytes().rstrip()[:-1] + (
            b',"tiny":1e-400,"samples":[{"calibration":[0.1234567890123456789012345,'
            b'-1.234567890123456789012345e-512,9876543210987654321098765432109876543210,'
            b'-0.0,"1e-400","\\\"},\\\"tiny\\\":0",true,null],"optional":null,'
            b'"wideDecimal":' + wide_decimal + b',"wideInteger":' + wide_integer + b'}]}\n'
        )
        path.write_bytes(payload)

        # Run the public legacy CLI from its usual layout, all in temporary storage.
        legacy = self.local / "legacy analyzer"
        target = legacy / "target"
        dependencies = target / "dependency"
        dependencies.mkdir(parents=True)
        shutil.copyfile(self.bundle / "analyze.py", legacy / "analyze.py")
        shutil.copyfile(self.jar, target / "java-call-analysis-0.1.0.jar")
        for jar in self.dependencies:
            shutil.copyfile(jar, dependencies / jar.name)
        legacy_result = self.local / "legacy.json"
        process = subprocess.run([
            str(PYTHON), *PYTHON_FLAGS, str(legacy / "analyze.py"), "--java-home", str(self.jdks[1]),
            "--source-root", str(project / spec["source"]), "--artifact", str(project / spec["artifact"]),
            "--metadata", str(path), "--module", spec["module"], "--include-package", spec["package"],
            "--entrypoint", spec["entrypoint"], "--output", str(legacy_result),
        ], cwd=self.local, env={"HOME": str(self.local), "TMPDIR": str(self.local), "LANG": "C.UTF-8"},
           text=True, capture_output=True, timeout=75)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)

        process, report = self.run_cli(spec=spec, index=1, project=project)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report["status"], "partial")
        self.assert_v1_consumer(self.output, project, spec, self.fingerprint)

        # Distinguish numeric tokens from strings and compare without binary-float rounding.
        def number(token):
            return ("number", token)

        expected = json.loads(payload, parse_float=number, parse_int=number)
        del expected["samples"][0]["optional"]  # v1 omits null object fields.
        for result_path in (legacy_result, self.output):
            with self.subTest(result=result_path.name):
                result = json.loads(result_path.read_bytes(), parse_float=number, parse_int=number)
                if result_path == legacy_result:
                    # Gson's numeric scanner treats tokens longer than its buffer as strings.
                    sample = result["metadata"]["samples"][0]
                    for key, raw_token in (("wideDecimal", wide_decimal), ("wideInteger", wide_integer)):
                        self.assertEqual(sample[key], raw_token.decode("ascii"))
                        sample[key] = number(sample[key])
                self.assertEqual(result["metadata"], expected)
                self.assertEqual(result["input"]["metadataInputSha256"], file_sha256(path))

    def test_unsupported_non_finite_metadata_preserves_previous_result(self):
        spec = PROJECTS[1]
        project = self.local / "numeric metadata"
        shutil.copytree(self.projects[1], project)
        path = project / "metadata.json"
        metadata = json.loads(path.read_bytes())
        metadata["measurements"] = [1.7976931348623157e308, -2.5e-200, "NaN"]
        path.write_text(json.dumps(metadata), encoding="utf-8")
        process, report = self.run_cli(spec=spec, index=1, project=project)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report["status"], "partial")
        result = self.assert_v1_consumer(self.output, project, spec, self.fingerprint)
        self.assertEqual(result["metadata"], metadata)
        previous = self.output.read_bytes()
        raw = json.dumps(metadata)[:-1]

        for field in ('"sampleMagnitude": %s', '"samples": [{"magnitude": %s}]'):
            for number in ("NaN", "Infinity", "-Infinity", "1e400", "-1E+400"):
                with self.subTest(field=field, number=number):
                    self.output.write_bytes(previous)
                    path.write_text(raw + ", " + (field % number) + "}", encoding="utf-8")
                    process, report = self.run_cli(spec=spec, index=1, project=project, before=previous)
                    self.assertEqual(process.returncode, 4, process.stderr + process.stdout)
                    self.assertEqual(report["status"], "unsupported")
                    self.assertIn("metadata", report["reason"])
                    self.assertEqual(process.stderr, "")

    def test_non_finite_candidate_from_jvm_preserves_previous_result(self):
        process, report = self.run_cli()
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report["status"], "partial")
        previous = self.output.read_bytes()

        source = self.local / "Main.java"
        source.write_text("""package io.jjamtong.analysis;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
public class Main {
    public static void main(String[] args) throws Exception {
        Path output = Path.of(args[Arrays.asList(args).indexOf("--output") + 1]);
        try (var candidate = Main.class.getResourceAsStream("/candidate.json")) {
            Files.copy(candidate, output);
        }
    }
}
""", encoding="utf-8")
        jar = compile_jar(self.jdks[0], (), self.local, self.local / "numeric-candidate", [source])
        with zipfile.ZipFile(jar, "a") as archive:
            archive.writestr("candidate.json", previous.rstrip()[:-1] + b',"sampleMagnitude":1e400}\n')
        self.bundle = self.local / "numeric candidate bundle"
        fingerprint = prepare_bundle(self.bundle, "numeric-candidate", jar, self.dependencies[:1])

        process, report = self.run_cli(before=previous, overrides={"approval-sha256": fingerprint})
        self.assertEqual(process.returncode, 1, process.stderr + process.stdout)
        self.assertEqual(report, {"status": "failed", "reason":
                                  "JSON number is outside the finite floating-point range"})

    def test_jvm_classpath_contains_only_approved_runtime_jars(self):
        source = self.local / "Main.java"
        source.write_text("""package io.jjamtong.analysis;
public class Main {
    public static void main(String[] args) {
        System.err.println(System.getProperty("java.class.path"));
        System.exit(1);
    }
}
""", encoding="utf-8")
        jar = compile_jar(self.jdks[0], (), self.local, self.local / "classpath-probe", [source])
        self.bundle = self.local / "probe bundle"
        dependency = self.dependencies[0]
        fingerprint = prepare_bundle(self.bundle, "classpath-fixture", jar, [dependency])
        shutil.copyfile(self.dependencies[1], self.bundle / "extra.jar")
        process = self.assert_rejected("failed", "Java analysis failed", code=1,
                                       overrides={"approval-sha256": fingerprint})
        names = [Path(path).name for path in process.stderr.strip().split(os.pathsep)]
        self.assertEqual(names, [jar.name, dependency.name])

    def test_explicit_config_changes_the_digest_and_scope(self):
        spec = PROJECTS[1]
        variants = [(), ("--exclude-package", "ocean.signal.spare")]
        results = []
        for extra in variants:
            process, _ = self.run_cli(spec=spec, index=1, extra=extra)
            self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
            results.append(json.loads(self.output.read_bytes()))
        before, after = results
        self.assertEqual(before["input"]["sourceTreeSha256"], after["input"]["sourceTreeSha256"])
        self.assertEqual(before["input"]["artifactSha256"], after["input"]["artifactSha256"])
        self.assertNotEqual(before["input"]["configSha256"], after["input"]["configSha256"])
        for result, present in [(before, True), (after, False)]:
            for tool in result["tools"].values():
                self.assertEqual(any(row["class"] == "ocean.signal.spare.Cabinet" for row in tool["methods"]), present)

    def test_replaced_approved_jars_are_rejected_before_java_starts(self):
        manifest = json.loads((self.bundle / "approval.json").read_bytes())
        # A release file claims support, but bin/java is intentionally missing. A launch
        # attempt would fail with missing-file status instead of the fingerprint status.
        pretend_jdk = self.local / "preflight-jdk"
        pretend_jdk.mkdir()
        (pretend_jdk / "release").write_text('JAVA_VERSION="17.0.1"\n', encoding="utf-8")
        for artifact in (manifest["analyzer"], manifest["dependencies"][0]):
            with self.subTest(file=artifact["file"]):
                original = self.bundle / artifact["file"]
                with original.open("ab") as stream:
                    stream.write(b"a different binary under the same release name")
                self.assert_rejected("rejected", "approved JAR fingerprint mismatch", code=5,
                                     overrides={"java-home": pretend_jdk})
                shutil.copyfile(self.pristine_bundle / artifact["file"], original)

    def test_approval_fingerprint_and_launcher_are_bound(self):
        self.assert_rejected("unknown", "fingerprint is required", code=3, omit=("approval-sha256",))
        self.assert_rejected("rejected", "manifest fingerprint mismatch", code=5,
                             overrides={"approval-sha256": "0" * 64})
        with (self.bundle / "analyze.py").open("ab") as launcher:
            launcher.write(b"\n# changed launcher\n")
        self.assert_rejected("rejected", "launcher fingerprint mismatch", code=5)

    def test_non_finite_approval_remains_unknown(self):
        manifest = self.bundle / "approval.json"
        original = manifest.read_bytes().rstrip()
        manifest.write_bytes(original[:-1] + b',"details":{"sampleMagnitude":1e400}}\n')
        self.assert_rejected("unknown", "approval manifest is unreadable", code=3,
                             overrides={"approval-sha256": file_sha256(manifest)})

    def test_missing_approval_files_and_input_return_unknown(self):
        self.assert_rejected("unknown", "required approval, input or output path is missing", code=3,
                             overrides={"artifact": "no-build.jar"})
        self.assert_rejected("unknown", "are required", code=3, omit=("source-root",))
        (self.bundle / self.dependencies[0].name).unlink()
        self.assert_rejected("unknown", "required approval, input or output path is missing", code=3)
        (self.bundle / "approval.json").unlink()
        self.assert_rejected("unknown", "required approval, input or output path is missing", code=3)

    def test_unsupported_jdk_archive_and_bytecode(self):
        unsupported_jdk = self.local / "old-jdk"
        unsupported_jdk.mkdir()
        (unsupported_jdk / "release").write_text('JAVA_VERSION="11.0.1"\n', encoding="utf-8")
        self.assert_rejected("unsupported", "JDK 17 or 21", code=4, overrides={"java-home": unsupported_jdk})
        self.assert_rejected("unsupported", "plain JARs", code=4, extra=("--artifact-format", "spring-boot"))
        project = self.local / "customer project"
        shutil.copytree(self.projects[0], project)
        (project / "bad.jar").write_text("not an archive", encoding="utf-8")
        self.assert_rejected("unsupported", "not a plain JAR", code=4, project=project,
                             overrides={"artifact": "bad.jar"})
        with zipfile.ZipFile(project / "nested.jar", "w") as archive:
            archive.writestr("BOOT-INF/classes/Terminal.class", b"")
        self.assert_rejected("unsupported", "single-release JAR", code=4, project=project,
                             overrides={"artifact": "nested.jar"})
        with zipfile.ZipFile(project / "version.jar", "w") as archive:
            archive.writestr("Version.class", bytes.fromhex("cafebabe00000041"))
        self.assert_rejected("unsupported", "Java 17 bytecode", code=4, project=project,
                             overrides={"artifact": "version.jar"})

    def test_input_escape_and_output_alias_are_denied(self):
        project = self.local / "customer project"
        shutil.copytree(self.projects[0], project)
        self.assert_rejected("rejected", "within --input-root", code=5, project=project,
                             overrides={"artifact": "../outside.jar"})
        (project / "escape.jar").symlink_to(self.jar)
        self.assert_rejected("failed", "escape.jar", code=1, project=project, overrides={"artifact": "escape.jar"})
        (project / "linked").symlink_to(Path(PROJECTS[0]["artifact"]).parent, target_is_directory=True)
        self.assert_rejected("failed", "linked", code=1, project=project, overrides={"source-root": "linked"})
        self.assert_rejected("failed", "linked", code=1, project=project,
                             overrides={"artifact": Path("linked") / Path(PROJECTS[0]["artifact"]).name})
        (project / PROJECTS[0]["source"] / "Outside.java").symlink_to(ROOT / "README.md")
        self.assert_rejected("rejected", "symbolic link in selected source", code=5, project=project)
        self.assert_rejected("rejected", "within --output-dir", code=5, overrides={"output": "../escape.json"})
        self.assert_rejected("rejected", "must be separate", code=5, project=project,
                             overrides={"output-dir": project})
        victim = self.local / "do not change"
        victim.write_bytes(SENTINEL)
        self.output.unlink()
        self.output.symlink_to(victim)
        self.assert_rejected("rejected", "regular file", code=5)
        self.assertTrue(self.output.is_symlink())

    def test_case_insensitive_directory_aliases_preserve_customer_jar(self):
        spec = PROJECTS[1]
        parent = self.local / "customer-layout"
        project = parent / "signals"
        shutil.copytree(self.projects[1], project)
        alias = project.with_name("SIGNALS")
        if not alias.exists() or not alias.samefile(project):
            self.skipTest("requires a case-insensitive filesystem")
        artifact = project / spec["artifact"]
        self.assertEqual(artifact.parent, project)
        before = artifact.read_bytes()
        contents = set(project.iterdir())
        for input_root, output_dir, name in (
            (project, alias, artifact.name),
            (project, alias / spec["source"], self.output.name),
            (project, parent.with_name(parent.name.upper()), self.output.name),
            (project, self.bundle.with_name(self.bundle.name.upper()), self.output.name),
        ):
            with self.subTest(input_root=input_root, output_dir=output_dir):
                self.assert_rejected("rejected", "must be separate", code=5, spec=spec, index=1, project=project,
                                     overrides={"input-root": input_root, "output-dir": output_dir, "output": name})
                self.assertEqual(artifact.read_bytes(), before)
                self.assertEqual(set(project.iterdir()), contents)
        self.assertEqual(set(parent.iterdir()), {project})

    def test_hardlinked_output_aliases_preserve_originals(self):
        spec = PROJECTS[0]
        project = self.local / "portable inputs"
        shutil.copytree(self.projects[0], project)
        dependency = json.loads((self.bundle / "approval.json").read_bytes())["dependencies"][0]["file"]
        files = (project / spec["artifact"], project / "metadata.json",
                 project / spec["source"] / spec["declaration"], self.bundle / dependency)
        for original in files:
            with self.subTest(file=original.name):
                alias = self.output_dir / (original.name + ".result.json")
                before = original.read_bytes()
                os.link(original, alias)
                try:
                    self.assertTrue(alias.samefile(original))
                    process, report = self.run_cli(project=project, overrides={"output": alias.name})
                    self.assertEqual(process.returncode, 5, process.stderr + process.stdout)
                    self.assertEqual(report["status"], "rejected")
                    self.assertIn("hard links", report["reason"])
                    self.assertTrue(alias.samefile(original))
                    self.assertEqual(original.read_bytes(), before)
                    self.assertEqual(alias.read_bytes(), before)
                    self.assertEqual(self.output.read_bytes(), SENTINEL)
                    self.assertEqual(set(self.output_dir.iterdir()), {self.output, alias})
                finally:
                    alias.unlink(missing_ok=True)

    @unittest.skipIf(os.geteuid() == 0, "mode-bit denial requires an unprivileged test user")
    def test_read_and_write_denial_preserve_previous_result(self):
        project = self.local / "unreadable-input"
        shutil.copytree(self.projects[0], project)
        for path in (project / PROJECTS[0]["artifact"], project / PROJECTS[0]["source"],
                     self.bundle / "approval.json"):
            with self.subTest(path=path):
                mode = path.stat().st_mode
                path.chmod(0)
                try:
                    self.assert_rejected("failed", "Permission denied", code=1, project=project)
                finally:
                    path.chmod(mode)
        self.output_dir.chmod(0o500)
        try:
            self.assert_rejected("failed", "Permission denied", code=1)
        finally:
            self.output_dir.chmod(0o700)

    def test_real_java_failure_and_10_mib_limit_preserve_previous_result(self):
        self.assert_rejected("failed", "Java analysis failed", code=1,
                             overrides={"entrypoint": "dispatch.entry.DoesNotExist"})
        project = self.local / "customer project"
        shutil.copytree(self.projects[0], project)
        # Exercise the real v1 Java streaming cap without a machine-dependent giant graph.
        (project / "metadata.json").write_text(json.dumps({"value": "a" * MAX_OUTPUT}), encoding="utf-8")
        process = self.assert_rejected("failed", "Java analysis failed", code=1, project=project)
        self.assertIn("analysis output exceeds 10 MiB", process.stderr)

    def test_offline_provenance_counts_toward_final_output_limit(self):
        project = self.local / "padding project"
        shutil.copytree(self.projects[0], project)
        process, report = self.run_cli(project=project)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        self.assertEqual(report["status"], "partial")
        previous = self.output.read_bytes()
        path = project / "metadata.json"
        metadata = json.loads(path.read_bytes())
        metadata["padding"] = "a" * (MAX_OUTPUT - len(previous))
        path.write_text(json.dumps(metadata), encoding="utf-8")
        process, report = self.run_cli(project=project, before=previous)
        self.assertEqual(process.returncode, 1, process.stderr + process.stdout)
        self.assertEqual(report, {"status": "failed", "reason": "analysis output exceeds 10 MiB"})

    @unittest.skipUnless(REPLAY_TIMEOUT, "set JJAMTONG_TEST_OFFLINE_TIMEOUT=1 for the 60-second case")
    def test_real_jvm_timeout_preserves_previous_result(self):
        source = self.local / "Main.java"
        source.write_text("""package io.jjamtong.analysis;
public class Main {
    public static void main(String[] args) throws Exception {
        System.err.println("deadline fixture entered JVM");
        new java.util.concurrent.CountDownLatch(1).await();
    }
}
""", encoding="utf-8")
        jar = compile_jar(self.jdks[0], (), self.local, self.local / "deadline", [source])
        self.bundle = self.local / "deadline bundle"
        fingerprint = prepare_bundle(self.bundle, "deadline-fixture", jar, self.dependencies[:1])
        process = self.assert_rejected("failed", "60-second analysis deadline", code=124,
                                       overrides={"approval-sha256": fingerprint})
        self.assertIn("deadline fixture entered JVM", process.stderr)

    def isolation_launcher(self, jdk, reads, writes):
        runtime = [str(Path(sys.base_prefix).resolve()), "/System", "/usr/lib", "/usr/share/zoneinfo", "/private/etc", "/dev"]
        executable = (*runtime[:1], str(jdk / "bin"))

        def locations(paths):
            return " ".join(f"(subpath {json.dumps(str(path))})" for path in paths)

        profile = (
            "(version 1) (deny default) (deny network*)"
            " (allow process-fork sysctl-read file-read-metadata)"
            f" (allow process-exec (literal {json.dumps(str(PYTHON))}) {locations(executable)})"
            f' (allow file-read* file-map-executable (literal "/") {locations([jdk, *runtime, *reads, *writes])})'
            f' (allow file-write* (literal "/dev/null") {locations(writes)})'
        )
        return ["/usr/bin/sandbox-exec", "-p", profile]

    @unittest.skipUnless(ISOLATED, "set JJAMTONG_TEST_OFFLINE_ISOLATION=1 on a macOS host")
    def test_build_and_analyze_without_checkout_cache_or_network(self):
        self.assertEqual(sys.platform, "darwin", "enforced isolation requires macOS sandbox-exec")
        outside = self.local / "synthetic-cache.jar"
        outside.write_bytes(b"cache outside the allowed phase paths")
        probe = """
import ctypes, os, sys
for path in sys.argv[1:]:
    try:
        with open(path, 'rb') as stream:
            stream.read(1)
    except PermissionError:
        continue
    raise SystemExit('read outside the allowlist succeeded')
try:
    with open(sys.argv[1], 'ab'):
        pass
except PermissionError:
    pass
else:
    raise SystemExit('write outside the allowlist succeeded')
check = ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
check.argtypes = ctypes.c_int, ctypes.c_char_p, ctypes.c_int
if any(check(os.getpid(), policy, 0) != 1 for policy in (b'network-inbound', b'network-outbound')):
    raise SystemExit('sandbox network denial was not applied')
"""
        for n, (spec, jdk) in enumerate(zip(PROJECTS, self.jdks)):
            with self.subTest(project=spec["module"]):
                project = self.local / spec["module"]
                write_project(project, spec)
                build_sandbox = self.isolation_launcher(jdk, [], [project])
                proof = subprocess.run([*build_sandbox, str(PYTHON), *PYTHON_FLAGS, "-c", probe,
                                        str(outside), str(ROOT / "README.md"), str(self.jar), str(self.dependencies[0])],
                                       cwd=project, text=True, capture_output=True, timeout=10)
                self.assertEqual(proof.returncode, 0, proof.stderr + proof.stdout)
                build_project(jdk, project, spec, launcher=build_sandbox)
                run_sandbox = self.isolation_launcher(jdk, [project, self.bundle], [self.output_dir])
                proof = subprocess.run([*run_sandbox, str(PYTHON), *PYTHON_FLAGS, "-c", probe,
                                        str(outside), str(ROOT / "README.md"), str(self.jar), str(self.dependencies[0])],
                                       cwd=self.output_dir, text=True, capture_output=True, timeout=10)
                self.assertEqual(proof.returncode, 0, proof.stderr + proof.stdout)
                process, report = self.run_cli(spec=spec, index=n, project=project, launcher=run_sandbox)
                self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
                self.assertEqual(report["status"], "partial")
                self.assert_v1_consumer(self.output, project, spec, self.fingerprint)
