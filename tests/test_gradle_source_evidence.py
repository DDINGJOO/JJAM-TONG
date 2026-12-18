"""#207 regressions for binding owner-exported Gradle evidence to Java collection."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from jjamtong.tools import project_analysis as project
from jjamtong.tools.build_inventory import evaluated_gradle, source_layout
from jjamtong.tools.build_inventory.inventory import canonical_json


REPO = Path(__file__).resolve().parents[1]
JAVA_HOME = Path(os.environ.get(
    "JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"
)).resolve()
STANDARD = [
    ("ledger", ":", "", "build.gradle", {"main": {"src/main/java": ""}}, ["main"]),
]
RELOCATED = [
    ("routing", ":core:router", "workloads/gateway", "gateway.gradle.kts", {
        "service": {"workloads/gateway/impl": "build", "shared/contracts/java": "contracts"},
        "generated": {"workloads/gateway/build/generated/sources": "generated"},
        "checks": {"workloads/gateway/src/main/java": "checks"},
    }, ["service", "generated"]),
    ("formatting", ":format", "components/text", "rules.gradle", {
        "implementation": {"components/text/source": "text"},
    }, ["implementation"]),
]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class GradleSourceEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()

    def git(self, root, *args):
        run = subprocess.run([
            "git", "-C", str(root), "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args,
        ], check=True, capture_output=True, text=True)
        return run.stdout.strip()

    def commit(self, root):
        self.git(root, "add", "-f", ".")
        self.git(root, "commit", "-qm", "fixture source", "--allow-empty")
        self.assertEqual(self.git(root, "status", "--porcelain", "--untracked-files=all"), "")
        return self.git(root, "rev-parse", "HEAD")

    def fixture(self, name, modules=STANDARD):
        root = self.base / name
        root.mkdir()
        self.git(root, "init", "-q")
        self.git(root, "config", "user.email", "fixture@example.invalid")
        self.git(root, "config", "user.name", "Source Evidence Fixture")
        self.git(root, "remote", "add", "origin", f"https://git.example.invalid/fixture-org/{name}.git")
        model_modules, declarations, selection, config_modules = [], [], [], []
        expected = {}
        source_number = 0
        for module, gradle_path, directory, build_file, sets, chosen in modules:
            descriptor = root / directory / build_file
            descriptor.parent.mkdir(parents=True, exist_ok=True)
            descriptor.write_text('throw new RuntimeException("target build must not execute")\n')
            file_sets, root_sets, config_roots = [], [], []
            for set_name, roots in sets.items():
                files = []
                for relative, package in roots.items():
                    source_number += 1
                    java = root / relative / package / f"Source{source_number}.java"
                    java.parent.mkdir(parents=True)
                    declaration = f"package {package};\n" if package else ""
                    java.write_text(declaration + f"class {java.stem} {{ int value() {{ return 1; }} }}\n")
                    resource = java.with_suffix(".txt")
                    resource.write_text("Resource bytes covered by the manifest\n")
                    for path in (java, resource):
                        files.append({"path": path.relative_to(root).as_posix(), "sha256": sha256(path.read_bytes())})
                    if set_name in chosen:
                        expected[java.relative_to(root).as_posix()] = module
                file_sets.append({"name": set_name, "sources": {"state": "present", "files": files}})
                root_sets.append({"name": set_name, "status": "complete", "directories": [
                    {"path": path, "origin": "owner-evaluated-gradle"} for path in roots
                ]})
                if set_name in chosen:
                    config_roots.extend(roots)
            model_modules.append({
                "id": module, "projectPath": gradle_path, "projectDir": directory, "buildFileName": build_file,
                "status": "evaluated", "sourceSets": file_sets,
                **{field: {"state": "unavailable", "files": []}
                   for field in ("generatedSources", "artifacts", "classpath", "conditions")},
                "dependencies": {"state": "present", "modules": []},
            })
            declarations.append({"id": module, "sourceSets": root_sets})
            selection.append({"id": module, "sourceSets": chosen})
            config_modules.append({"id": module, "sourceRoots": sorted(config_roots, reverse=True)})

        evidence = {
            "schema": "jjamtong.gradle-source-evidence.v1",
            "model": {
                "schema": evaluated_gradle.SCHEMA,
                "repository": self.git(root, "config", "--get", "remote.origin.url").removesuffix(".git"),
                "revision": self.commit(root), "build": f"export-{name}",
                "recordedAt": "2026-11-18T01:02:03.000000Z", "producer": {"name": "owner-ci", "version": "1"},
                "gradleVersion": "8.10", "wrapperVersion": "8.10", "moduleCoverage": "complete",
                "modules": model_modules,
            },
            "sourceRoots": {"schema": source_layout.SCHEMA, "modules": declarations},
            "selection": {"modules": selection},
        }
        config_modules.sort(key=lambda item: item["id"], reverse=True)
        config = {
            "schema": project.SCHEMA, "sourceRoot": str(root), "javaHome": str(JAVA_HOME),
            "tenant": "source-evidence-test", "modules": config_modules,
        }
        return root, config, evidence, expected

    def paths(self, label, config, evidence):
        project_path = self.base / f"{label}-project.json"
        evidence_path = self.base / f"{label}-evidence.json"
        project_path.write_text(json.dumps(config))
        evidence_path.write_text(json.dumps(evidence))
        return project_path, evidence_path, self.base / f"{label}-result"

    def capture_sha256(self, root, expected):
        entries = []
        for relative in sorted(expected):
            data = (root / relative).read_bytes()
            entries.append({"relative": relative, "bytes": len(data), "sha256": sha256(data)})
        frame = {"entries": entries, "totalBytes": sum(item["bytes"] for item in entries)}
        return sha256(canonical_json(frame))

    def assert_rejected(self, label, config, evidence, **options):
        project_path, evidence_path, output = self.paths(label, config, evidence)
        with self.assertRaises(ValueError):
            project.collect_project(project_path, output, label, gradle_evidence=evidence_path, **options)
        self.assertFalse((output / "workspace.json").exists())
        self.assertFalse((output / "receipt.json").exists())
        return output

    @unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 is required")
    def test_cli_binds_real_collector_to_standard_and_relocated_layouts(self):
        selection_hashes = set()
        for name, modules in (("standard", STANDARD), ("relocated", RELOCATED)):
            with self.subTest(layout=name):
                root, config, evidence, expected = self.fixture(name, modules)
                project_path, evidence_path, output = self.paths(name, config, evidence)
                run = subprocess.run([
                    sys.executable, "-m", "jjamtong.tools.project_analysis", "collect", "--project", str(project_path),
                    "--output", str(output), "--run-id", name, "--gradle-evidence", str(evidence_path),
                ], cwd=REPO, text=True, capture_output=True, timeout=180)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                receipt = json.loads((output / "receipt.json").read_text())
                snapshot = json.loads((output / "source.json").read_text())
                self.assertEqual(receipt["status"], "PUBLISHED")
                self.assertTrue((output / "workspace.json").is_file())
                self.assertIsNone(receipt["runtimeModule"])
                binding = receipt["gradleSourceEvidence"]
                model = evidence["model"]
                for key in ("repository", "revision", "build"):
                    self.assertEqual(binding[key], model[key])
                self.assertEqual(binding["modelSha256"], sha256(canonical_json(model)))
                manifest = evaluated_gradle.to_build_manifest(model)["manifest"]
                verified = json.loads((output / binding["snapshot"]).read_text())
                self.assertEqual(verified["manifest"], manifest)
                self.assertEqual(binding["manifestSha256"], sha256(canonical_json(manifest)))
                self.assertEqual(binding["verificationSha256"], sha256(canonical_json(verified["verification"])))
                selection_hash = binding["sourceSelectionSha256"]
                self.assertRegex(selection_hash, r"\A[0-9a-f]{64}\Z")
                self.assertNotIn(selection_hash, selection_hashes)
                selection_hashes.add(selection_hash)
                captured = snapshot["provenance"]["inputCapture"]
                self.assertEqual(captured["entryCount"], len(expected))
                self.assertEqual(binding["inputCaptureSha256"], captured["manifestSha256"])
                self.assertEqual(binding["inputCaptureSha256"], self.capture_sha256(root, expected))
                self.assertEqual({row["path"]: row["module"] for row in snapshot["methods"]}, expected)
                self.assertEqual(snapshot["service"]["revision"], model["revision"])
                self.assertFalse(snapshot["service"]["dirty"])
                self.assertEqual(self.git(root, "status", "--porcelain", "--untracked-files=all"), "")

    def test_rejects_revision_mismatch_with_identical_files_in_a_clean_checkout(self):
        root, config, evidence, _ = self.fixture("revision")
        self.assertNotEqual(self.commit(root), evidence["model"]["revision"])
        self.assert_rejected("revision", config, evidence)

    def test_rejects_origin_mismatch_with_same_repository_path(self):
        root, config, evidence, _ = self.fixture("wrong-origin")
        self.git(root, "remote", "set-url", "origin", "https://mirror.example.invalid/fixture-org/wrong-origin.git")
        self.assert_rejected("wrong-origin", config, evidence)

    def test_rejects_dirty_checkout_with_unchanged_manifest_files(self):
        root, config, evidence, _ = self.fixture("dirty")
        (root / "untracked.txt").write_text("Outside the manifest and analyzer inputs\n")
        self.assert_rejected("dirty", config, evidence)

    def test_rejects_selected_java_hidden_from_git_worktree_checks(self):
        for name, flag in (("assumed", "--assume-unchanged"), ("skipped", "--skip-worktree")):
            with self.subTest(flag=flag):
                root, config, evidence, expected = self.fixture(name)
                relative = next(iter(expected))
                java = root / relative
                self.git(root, "update-index", flag, relative)
                java.write_bytes(java.read_bytes().replace(b"return 1", b"return 3"))
                files = evidence["model"]["modules"][0]["sourceSets"][0]["sources"]["files"]
                next(item for item in files if item["path"] == relative)["sha256"] = sha256(java.read_bytes())
                self.assertEqual(self.git(root, "status", "--porcelain"), "")
                self.assert_rejected(name, config, evidence)

    def test_rejects_unknown_envelope_field(self):
        _, config, evidence, _ = self.fixture("envelope")
        self.assert_rejected("envelope", config, {**evidence, "unexpected": True})

    def test_rejects_partial_model_and_partial_source_sets(self):
        _, config, evidence, _ = self.fixture("partial", RELOCATED)
        evidence["model"]["moduleCoverage"] = "partial"
        self.assert_rejected("partial-model", config, evidence)
        evidence["model"]["moduleCoverage"] = "complete"
        evidence["selection"]["modules"][0]["sourceSets"] = ["service"]
        self.assert_rejected("missing-selected-set", config, evidence)
        evidence["selection"]["modules"][0]["sourceSets"] = ["service", "generated"]
        declaration = evidence["sourceRoots"]["modules"][0]["sourceSets"][1]
        declaration.update(status="partial", directories=[])
        self.assert_rejected("partial-source-root-declaration", config, evidence)

    def test_rejects_undeclared_java_in_a_selected_root_of_the_matching_revision(self):
        for name, relative, package in (
            ("unexpected", "src/main/java/Unexpected.java", ""),
            ("nested-build-package", "src/main/java/build/Unexpected.java", "package build; "),
        ):
            with self.subTest(path=relative):
                root, config, evidence, _ = self.fixture(name)
                java = root / relative
                java.parent.mkdir(parents=True, exist_ok=True)
                java.write_text(package + "class Unexpected { int value() { return 1; } }\n")
                evidence["model"]["revision"] = self.commit(root)
                self.assert_rejected(name, config, evidence)

    def test_rejects_swapped_source_sets_with_identical_module_roots_and_files(self):
        _, config, evidence, _ = self.fixture("swapped", RELOCATED)
        service, generated, _ = evidence["sourceRoots"]["modules"][0]["sourceSets"]
        service["directories"], generated["directories"] = generated["directories"], service["directories"]
        self.assert_rejected("swapped", config, evidence)

    def test_rejects_changed_manifest_resource_outside_the_collector_java_inputs(self):
        root, config, evidence, expected = self.fixture("changed-resource")
        resource = (root / next(iter(expected))).with_suffix(".txt")
        resource.write_text("Changed resource bytes\n")
        evidence["model"]["revision"] = self.commit(root)
        self.assert_rejected("changed-resource", config, evidence)

    def test_rejects_runtime_artifact_and_classpath_options_before_collection(self):
        root, config, evidence, _ = self.fixture("unsupported")
        with ZipFile(root / "owner.jar", "w") as jar:
            jar.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n\n")
        (root / "owner-build.json").write_text("{}")
        evidence["model"]["revision"] = self.commit(root)
        artifact_config = {**config, "modules": [dict(config["modules"][0], artifact="owner.jar",
                                                    buildManifest="owner-build.json", includePackage="app")]}
        for label, config_variant, options in (
            ("artifact", artifact_config, {}),
            ("runtime-module", config, {"runtime_module": "ledger"}),
            ("publish-index", config, {"publish_index": True}),
            ("classpath", {**config, "classpathJars": ["owner.jar"]}, {}),
        ):
            with self.subTest(option=label):
                output = self.assert_rejected(label, config_variant, evidence, **options)
                self.assertFalse((output / "source.json").exists())

    @unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 is required")
    def test_rejects_real_collection_of_same_size_edit_after_preflight(self):
        root, config, evidence, expected = self.fixture("race")
        relative = next(iter(expected))
        java = root / relative
        original = java.read_bytes()
        changed = original.replace(b"return 1", b"return 2")
        self.assertNotEqual(original, changed)
        self.assertEqual(len(original), len(changed))
        # Keep the Git status clean so the recorded byte digest distinguishes the edit.
        original_capture = self.capture_sha256(root, expected)
        collected = []
        real_run = subprocess.run

        def edit_before_collector(command, *args, **kwargs):
            if list(command[1:3]) != ["-m", "jjamtong.tools.service_analysis.collect"]:
                return real_run(command, *args, **kwargs)
            self.git(root, "update-index", "--assume-unchanged", relative)
            java.write_bytes(changed)
            try:
                self.assertEqual(self.git(root, "status", "--porcelain", "--untracked-files=all"), "")
                run = real_run(command, *args, **kwargs)
                snapshot_path = Path(command[command.index("--output") + 1])
                snapshot = json.loads(snapshot_path.read_text())
                self.assertFalse(snapshot["service"]["dirty"])
                self.assertEqual(snapshot["service"]["revision"], evidence["model"]["revision"])
                capture = snapshot["provenance"]["inputCapture"]["manifestSha256"]
                self.assertEqual(capture, self.capture_sha256(root, expected))
                collected.append(capture)
                return run
            finally:
                java.write_bytes(original)
                self.git(root, "update-index", "--no-assume-unchanged", relative)

        with patch.object(project.subprocess, "run", side_effect=edit_before_collector):
            output = self.assert_rejected("race", config, evidence)
        self.assertFalse((output / "source.json").exists())
        self.assertEqual(len(collected), 1)
        self.assertNotEqual(collected[0], original_capture)
        self.assertEqual(self.capture_sha256(root, expected), original_capture)

    @unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 is required")
    def test_rejects_source_edit_after_collector_captured_matching_bytes(self):
        root, config, evidence, expected = self.fixture("late-edit")
        relative = next(iter(expected))
        java = root / relative
        original = java.read_bytes()
        real_run = subprocess.run

        def edit_after_collector(command, *args, **kwargs):
            run = real_run(command, *args, **kwargs)
            if list(command[1:3]) == ["-m", "jjamtong.tools.service_analysis.collect"]:
                self.git(root, "update-index", "--assume-unchanged", relative)
                java.write_bytes(original.replace(b"return 1", b"return 5"))
                self.assertEqual(self.git(root, "status", "--porcelain"), "")
            return run

        with patch.object(project.subprocess, "run", side_effect=edit_after_collector):
            output = self.assert_rejected("late-edit", config, evidence)
        self.assertNotEqual(java.read_bytes(), original)
        self.assertFalse((output / "source.json").exists())
        self.assertFalse((output / "gradle-build-snapshot.json").exists())

    @unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 is required")
    def test_receipt_failure_does_not_publish_the_verified_workspace(self):
        _, config, evidence, _ = self.fixture("receipt-failure")
        project_path, evidence_path, output = self.paths("receipt-failure", config, evidence)
        write = project._write

        def fail_after_receipt_write(path, value):
            write(path, value)
            if path.name == "receipt.json":
                raise OSError("receipt unavailable")

        with patch.object(project, "_write", side_effect=fail_after_receipt_write):
            with self.assertRaisesRegex(OSError, "receipt unavailable"):
                project.collect_project(project_path, output, "receipt-failure", gradle_evidence=evidence_path)
        for filename in ("workspace.json", "receipt.json", "source.json", "gradle-build-snapshot.json"):
            self.assertFalse((output / filename).exists(), filename)
        self.assertFalse(json.loads((output / "failure.json").read_text())["published"])

    @unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 is required")
    def test_legacy_runtime_binding_stays_out_of_gradle_evidence(self):
        from jjamtong.tools import boot_evidence
        from jjamtong.tools.service_analysis.runtime import SourceRuntimeWorkspace

        root, config, evidence, _ = self.fixture("legacy-runtime")
        (root / "manifest.json").write_text('{"build": "existing"}')
        (root / "owner.jar").touch()
        config["modules"][0].update(artifact="owner.jar", buildManifest="manifest.json", includePackage="app")
        index = {
            "buildIdentity": {key: evidence["model"][key] for key in ("repository", "revision", "build")},
            "analysisRunId": "existing", "indexSha256": "a" * 64,
        }
        project_path, _, output = self.paths("legacy-runtime", config, evidence)
        with patch.object(boot_evidence, "publish", return_value=index), patch.object(
            SourceRuntimeWorkspace, "runtime_context", return_value={"bindings": [{"availability": "LINKED"}]},
        ):
            result = project.collect_project(project_path, output, "legacy-runtime")
        self.assertEqual(result["runtimeModule"], config["modules"][0]["id"])
        self.assertNotIn("gradleSourceEvidence", result)
        self.assertTrue((output / "workspace.json").is_file())

    @unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 is required")
    def test_legacy_collection_still_publishes_without_gradle_evidence(self):
        root, config, evidence, expected = self.fixture("legacy")
        selected_java = root / "src/main/java/build/Selected.java"
        # An explicit source root includes packages named build, even without Gradle evidence.
        expected[selected_java.relative_to(root).as_posix()] = "ledger"
        selected_java.parent.mkdir()
        selected_java.write_text("package build; class Selected { void included() {} }\n")
        self.commit(root)
        project_path, _, output = self.paths("legacy", config, evidence)
        result = project.collect_project(project_path, output, "legacy")
        self.assertEqual(result["status"], "PUBLISHED")
        self.assertNotIn("gradleSourceEvidence", result)
        self.assertTrue((output / "workspace.json").is_file())
        snapshot = json.loads((output / "source.json").read_text())
        self.assertEqual({row["path"]: row["module"] for row in snapshot["methods"]}, expected)


if __name__ == "__main__":
    unittest.main()
