"""Consumer regressions: unrelated projects use the same entry point and schema."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from jjamtong.tools import project_analysis as project

JAVA_HOME = Path("/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home")


class ProjectAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name).resolve()

    def tearDown(self):
        self.temporary.cleanup()

    def fixture(self, name, modules):
        root = self.base / name
        root.mkdir()
        for module in modules:
            for number, source in enumerate(module["sourceRoots"]):
                directory = root / source / ("zeta" if number == 0 else "alpha")
                directory.mkdir(parents=True)
                cls = "Catalog" if number == 0 else "Audit"
                package = directory.name
                (directory / (cls + ".java")).write_text(
                    "package " + package + "; import org.springframework.web.bind.annotation.*; "
                    "@RestController public class " + cls + " { @GetMapping(\"/" + name +
                    "\") public String view() { return \"ok\"; } }\n")
        # A target-specific runner must never be invoked to collect source.
        (root / "build.gradle").write_text("throw new RuntimeException('must not execute')\n")
        for args in [("init", "-q"), ("config", "user.email", "test@example.invalid"),
                     ("config", "user.name", "portability"),
                     ("remote", "add", "origin", "https://example.invalid/" + name + ".git"),
                     ("add", "."), ("commit", "-qm", "fixture")]:
            subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
        config = {"schema": project.SCHEMA, "sourceRoot": str(root), "javaHome": str(JAVA_HOME),
                  "tenant": "consumer-local", "modules": modules}
        path = self.base / (name + ".json")
        path.write_text(json.dumps(config))
        return root, path, config

    def test_same_entry_point_collects_unrelated_root_nested_and_multi_source_projects(self):
        cases = [
            ("catalog", [{"id": "catalog-api", "sourceRoots": ["src/main/java"]}]),
            ("billing", [{"id": "payment", "sourceRoots": ["services/deep/http/source"]}]),
            ("warehouse", [{"id": "inventory", "sourceRoots": ["alpha/code", "omega/generated"]}]),
        ]
        for name, modules in cases:
            with self.subTest(project=name):
                root, path, _config = self.fixture(name, modules)
                output = self.base / (name + "-result")
                result = project.collect_project(path, output, "run-" + name)
                snapshot = json.loads((output / "source.json").read_text())
                self.assertEqual(result["status"], "PUBLISHED")
                self.assertEqual(result["runtimeModule"], None)
                self.assertEqual(result["moduleStatus"][0]["runtime"], "NOT_CONFIGURED")
                self.assertEqual({item["module"] for item in snapshot["methods"]}, {modules[0]["id"]})
                self.assertTrue(all(endpoint["path"] == "/" + name for endpoint in snapshot["endpoints"]))
                self.assertEqual(snapshot["provenance"]["sourceLayout"], project.source_layout(project.load_project(path)))
                self.assertEqual(subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"], text=True), "")

    def test_multi_root_project_frame_matches_real_collector_repository_path_order(self):
        from jjamtong.tools.service_analysis.runtime import SourceRuntimeWorkspace
        roots = ["alpha/source", "omega/source"]
        root, path, _ = self.fixture("distinct-order", [{"id": "orders", "sourceRoots": roots}])
        output = self.base / "frame-result"
        project.collect_project(path, output, "frame-run")
        snapshot = json.loads((output / "source.json").read_text())
        actual, _ = SourceRuntimeWorkspace._project_frame(root, roots)
        self.assertEqual(actual, snapshot["service"]["sourceSha256"])

    def test_empty_additional_root_has_same_frame_in_collector_and_runtime(self):
        from jjamtong.tools.service_analysis.runtime import SourceRuntimeWorkspace
        root, path, config = self.fixture("optional-root", [{"id": "orders", "sourceRoots": ["java"]}])
        (root / "generated/optional").mkdir(parents=True)
        config["modules"][0]["sourceRoots"].append("generated/optional")
        path.write_text(json.dumps(config))
        output = self.base / "optional-root-result"
        project.collect_project(path, output, "optional-root-run")
        snapshot = json.loads((output / "source.json").read_text())
        actual, _ = SourceRuntimeWorkspace._project_frame(root, config["modules"][0]["sourceRoots"])
        self.assertEqual(actual, snapshot["service"]["sourceSha256"])

    def test_source_only_does_not_publish_a_fabricated_method_index(self):
        _, path, _ = self.fixture("source-only", [{"id": "api", "sourceRoots": ["java"]}])
        output = self.base / "source-only-result"
        with self.assertRaisesRegex(ValueError, "without existing build"):
            project.collect_project(path, output, "no-build", publish_index=True)
        self.assertFalse(output.exists())

    def test_invalid_layouts_and_incomplete_build_inputs_reject_before_execution(self):
        root, path, config = self.fixture("invalid", [{"id": "api", "sourceRoots": ["java"]}])
        (root / "alias").symlink_to(root / "java", target_is_directory=True)
        for change in [
            {"id": "api", "sourceRoots": ["../outside"]},
            {"id": "api", "sourceRoots": ["java", "java/zeta"]},
            {"id": "api", "sourceRoots": ["alias"]},
            {"id": "api", "sourceRoots": ["java"], "artifact": "target/app.jar"},
        ]:
            config["modules"] = [change]
            path.write_text(json.dumps(config))
            with self.assertRaises(ValueError):
                project.load_project(path)

    def test_classpath_jars_are_optional_and_invalid_inputs_reject_before_collection(self):
        root, path, config = self.fixture("classpath-inputs", [{"id": "api", "sourceRoots": ["java"]}])
        self.assertEqual(project.load_project(path).get("classpathJars", []), [])
        config["classpathJars"] = []
        path.write_text(json.dumps(config))
        self.assertEqual(project.load_project(path).get("classpathJars"), [])
        dependency = root / "evidence" / "security-core.jar"
        dependency.parent.mkdir()
        dependency.write_bytes(b"synthetic jar input")
        malformed = root / "evidence" / "not-a-jar.txt"
        malformed.write_bytes(b"not a jar path")
        oversized = root / "evidence" / "oversized.jar"
        with oversized.open("wb") as stream:
            stream.truncate(32 * 1024 * 1024 + 1)
        linked = root / "evidence" / "linked.jar"
        linked.symlink_to(dependency)
        invalid_values = [
            "not-a-list",
            ["../outside.jar"],
            ["evidence/missing.jar"],
            ["evidence/not-a-jar.txt"],
            ["evidence/linked.jar"],
            ["evidence/security-core.jar", "evidence/security-core.jar"],
            ["evidence/oversized.jar"],
            ["evidence/security-core.jar"] * 9,
        ]
        for classpath_jars in invalid_values:
            with self.subTest(classpathJars=classpath_jars):
                config["classpathJars"] = classpath_jars
                path.write_text(json.dumps(config))
                with self.assertRaises(ValueError):
                    project.load_project(path)

    def test_classpath_aggregate_budget_rejects_before_output_or_collector(self):
        root, path, config = self.fixture(
            "aggregate-inputs", [{"id": "catalog", "sourceRoots": ["components/http/java"]}])
        dependencies = root / "dependency-evidence"
        dependencies.mkdir()
        paths = []
        for number, size in enumerate((32 * 1024 * 1024, 32 * 1024 * 1024, 1)):
            jar = dependencies / (str(number) + ".jar")
            with jar.open("wb") as stream:
                stream.truncate(size)
            paths.append(jar.relative_to(root).as_posix())
        config["classpathJars"] = paths
        path.write_text(json.dumps(config))
        output = self.base / "aggregate-rejected"
        with patch.object(project.subprocess, "run") as collector:
            with self.assertRaisesRegex(ValueError, "budget"):
                project.load_project(path)
            with self.assertRaisesRegex(ValueError, "budget"):
                project.collect_project(path, output, "aggregate-run")
        collector.assert_not_called()
        self.assertFalse(output.exists())

    def test_classpath_jars_forward_as_repeated_collector_options_for_nested_module(self):
        root, path, config = self.fixture(
            "classpath-argv", [{"id": "orders", "sourceRoots": ["services/http/source"]}])
        first = root / "evidence" / "identity.jar"
        second = root / "shared" / "security-core.jar"
        first.parent.mkdir()
        second.parent.mkdir()
        first.write_bytes(b"first explicit dependency")
        second.write_bytes(b"second explicit dependency")
        config["classpathJars"] = ["evidence/identity.jar", "shared/security-core.jar"]
        path.write_text(json.dumps(config))
        captured = []

        def reject_after_capture(command, **_kwargs):
            captured.extend(command)
            raise subprocess.CalledProcessError(1, command)

        with patch.object(project.subprocess, "run", side_effect=reject_after_capture):
            with self.assertRaises(subprocess.CalledProcessError):
                project.collect_project(path, self.base / "classpath-argv-result", "classpath-run")
        self.assertEqual(captured.count("--classpath-jar"), 2)
        self.assertEqual(
            [captured[index + 1] for index, value in enumerate(captured) if value == "--classpath-jar"],
            [str(first.resolve()), str(second.resolve())])

    def test_collector_failure_is_retained_without_success_pointer(self):
        _, path, _ = self.fixture("failure", [{"id": "api", "sourceRoots": ["java"]}])
        output = self.base / "failed-result"
        with patch.object(project.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["analyzer"])):
            with self.assertRaises(subprocess.CalledProcessError):
                project.collect_project(path, output, "failed-run")
        self.assertFalse((output / "workspace.json").exists())
        self.assertEqual(json.loads((output / "failure.json").read_text())["published"], False)

    def test_missing_module_or_linked_source_cannot_replace_a_valid_generation(self):
        root, path, config = self.fixture("coverage", [{"id": "catalog", "sourceRoots": ["java"]}])
        valid = self.base / "valid-generation"
        project.collect_project(path, valid, "valid-generation")
        previous = (valid / "workspace.json").read_bytes()
        (root / "empty/code").mkdir(parents=True)
        config["modules"].append({"id": "missing-source-module", "sourceRoots": ["empty/code"]})
        path.write_text(json.dumps(config))
        incomplete = self.base / "incomplete-generation"
        with self.assertRaises(subprocess.CalledProcessError):
            project.collect_project(path, incomplete, "incomplete-generation")
        self.assertFalse((incomplete / "workspace.json").exists())
        self.assertFalse((incomplete / "receipt.json").exists())
        self.assertEqual((valid / "workspace.json").read_bytes(), previous)
        config["modules"].pop()
        path.write_text(json.dumps(config))
        (root / "external").mkdir()
        (root / "external/Linked.java").write_text("class Linked {}\n")
        (root / "java/linked").symlink_to(root / "external", target_is_directory=True)
        linked = self.base / "linked-generation"
        with self.assertRaises(subprocess.CalledProcessError):
            project.collect_project(path, linked, "linked-generation")
        self.assertFalse((linked / "workspace.json").exists())
        self.assertFalse((linked / "receipt.json").exists())
        self.assertEqual((valid / "workspace.json").read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
