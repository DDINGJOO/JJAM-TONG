"""Explicit source-layout collection contracts using synthetic Java projects only."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[3]
JAVA_HOME = Path(os.environ.get("JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"))


@unittest.skipUnless((JAVA_HOME / "bin" / "javac").is_file(), "An explicit JDK 21 installation is required")
class ModuleLayoutTests(unittest.TestCase):
    def collect(self, root: Path, output: Path, layout: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
             "--output", str(output), "--java-home", str(JAVA_HOME)]
             + (["--module-layout", str(layout)] if layout is not None else []),
            cwd=REPO, text=True, capture_output=True, timeout=80,
        )

    def write_layout(self, root: Path, modules: list[dict]) -> Path:
        path = root / "source-layout.json"
        path.write_text(json.dumps({"schema": "jjamtong.source-layout.v1", "modules": modules}), encoding="utf-8")
        return path

    def test_discovery_preserves_legacy_cache_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "checkout"
            source = root / "src/main/java/pkg"
            source.mkdir(parents=True)
            (source / "Web.java").write_text("package pkg; class Web { void call() {} }\n")
            cache = root / ".local/cache/src/main/java/pkg"
            cache.mkdir(parents=True)
            (cache / "Cached.java").write_text("package pkg; class Cached { void included() {} }\n")
            build = root / "custom/build/generated/src/main/java/pkg"
            build.mkdir(parents=True)
            (build / "Build.java").write_text("package pkg; class Build { void excluded() {} }\n")
            output = root / "snapshot.json"
            run = self.collect(root, output)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            data = json.loads(output.read_text())
            self.assertEqual(data["metrics"]["sourceFiles"], 2)
            self.assertEqual([module["id"] for module in data["modules"]], [".local/cache", "root"])
            self.assertEqual({method["name"] for method in data["methods"]}, {"call", "included"})
            self.assertNotIn("sourceLayout", data["provenance"])

    def test_discovery_skips_legacy_root_and_descendant_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "service-project"
            source = root / "service/src/main/java/example"
            source.mkdir(parents=True)
            (source / "Local.java").write_text("package example; class Local { void included() {} }\n")
            outside = Path(directory) / "outside"
            outside.mkdir()
            target = outside / "Foreign.java"
            target.write_text("package example; class Foreign { void excluded() {} }\n")
            linked_root = root / "other/src/main/java"
            linked_root.parent.mkdir(parents=True)
            output = root / "snapshot.json"
            baseline = self.collect(root, output)
            self.assertEqual(baseline.returncode, 0, baseline.stderr[-2000:])
            previous = json.loads(output.read_text())
            for path, destination in (
                (linked_root, outside),
                (source / "vendor", outside),
                (source / "Foreign.java", target),
                (source / "README-link", target),
            ):
                with self.subTest(path=path.name):
                    path.symlink_to(destination, target_is_directory=destination.is_dir())
                    try:
                        run = self.collect(root, output)
                        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                        actual = json.loads(output.read_text())
                        self.assertEqual(actual["metrics"]["sourceFiles"], 1)
                        self.assertEqual(actual["service"]["sourceSha256"], previous["service"]["sourceSha256"])
                        self.assertEqual(actual["methods"], previous["methods"])
                    finally:
                        path.unlink()

    def test_explicit_custom_roots_assign_logical_modules_before_edges_and_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            first = root / "components/core-a/code/sample"
            second = root / "generated sources/core-b/java/sample"
            web = root / "interfaces/http/source/sample"
            excluded = root / "unselected/src/main/java/sample"
            for package in (first, second, web, excluded):
                package.mkdir(parents=True)
            (first / "Helper.java").write_text("package sample; class Helper { static void one() {} }\n", encoding="utf-8")
            (second / "Extra.java").write_text("package sample; class Extra { static void two() {} }\n", encoding="utf-8")
            (web / "Api.java").write_text(
                "package sample; class Api { void invoke() { Helper.one(); Extra.two(); } }\n", encoding="utf-8")
            (excluded / "Decoy.java").write_text("package sample; class Decoy { void ignored() {} }\n", encoding="utf-8")
            layout = self.write_layout(root, [
                {"id": "http-api", "sourceRoots": ["interfaces/http/source"]},
                {"id": "core.logic", "sourceRoots": ["generated sources/core-b/java", "components/core-a/code"]},
            ])
            output = root / "snapshot.json"
            run = self.collect(root, output, layout)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual([module["id"] for module in data["modules"]], ["core.logic", "http-api"])
            self.assertEqual(data["provenance"]["sourceLayout"], {
                "schema": "jjamtong.source-layout.v1",
                "modules": [
                    {"id": "core.logic", "sourceRoots": ["components/core-a/code", "generated sources/core-b/java"]},
                    {"id": "http-api", "sourceRoots": ["interfaces/http/source"]},
                ],
            })
            self.assertEqual(len(data["provenance"]["sourceLayoutFingerprintSha256"]), 64)
            self.assertEqual(len(data["provenance"]["comparisonProvenanceFingerprintSha256"]), 64)
            methods = {method["name"]: method for method in data["methods"]}
            self.assertEqual(set(methods), {"invoke", "one", "two"})
            self.assertEqual(methods["invoke"]["module"], "http-api")
            self.assertEqual(methods["invoke"]["id"], hashlib.sha256(
                b"http-api:sample.Api#invoke()@interfaces/http/source/sample/Api.java:0"
            ).hexdigest())
            self.assertEqual(methods["invoke"]["line"], 1)
            self.assertEqual({methods[name]["module"] for name in ("one", "two")}, {"core.logic"})
            self.assertEqual({edge["target"] for edge in data["edges"]}, {methods["one"]["id"], methods["two"]["id"]})
            paths = [first / "Helper.java", second / "Extra.java", web / "Api.java"]
            self.assertEqual({method["path"] for method in data["methods"]}, {path.relative_to(root).as_posix() for path in paths})
            frame = hashlib.sha256()
            for path in sorted(paths):
                for value in (path.relative_to(root).as_posix().encode("utf-8"), path.read_bytes()):
                    frame.update(len(value).to_bytes(8, "big"))
                    frame.update(value)
            self.assertEqual(data["service"]["sourceSha256"], frame.hexdigest())
            reordered_layout = self.write_layout(root, [
                {"id": "core.logic", "sourceRoots": ["components/core-a/code", "generated sources/core-b/java"]},
                {"id": "http-api", "sourceRoots": ["interfaces/http/source"]},
            ])
            reordered = root / "reordered.json"
            run = self.collect(root, reordered, reordered_layout)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            reordered_data = json.loads(reordered.read_text(encoding="utf-8"))
            for field in ("sourceLayoutFingerprintSha256", "comparisonProvenanceFingerprintSha256"):
                self.assertEqual(reordered_data["provenance"][field], data["provenance"][field])
            changed_layout = self.write_layout(root, [
                {"id": "http-api-v2", "sourceRoots": ["interfaces/http/source"]},
                {"id": "core.logic", "sourceRoots": ["components/core-a/code", "generated sources/core-b/java"]},
            ])
            changed = root / "changed-layout.json"
            changed_run = self.collect(root, changed, changed_layout)
            self.assertEqual(changed_run.returncode, 0, changed_run.stderr[-2000:])
            changed_data = json.loads(changed.read_text(encoding="utf-8"))
            self.assertEqual(changed_data["service"]["sourceSha256"], data["service"]["sourceSha256"])
            self.assertEqual({row["source"] for row in changed_data["edges"]}, {
                hashlib.sha256(b"http-api-v2:sample.Api#invoke()@interfaces/http/source/sample/Api.java:0").hexdigest()
            })
            self.assertNotEqual(data["provenance"]["sourceLayoutFingerprintSha256"],
                                changed_data["provenance"]["sourceLayoutFingerprintSha256"])
            self.assertNotEqual(data["provenance"]["comparisonProvenanceFingerprintSha256"],
                                changed_data["provenance"]["comparisonProvenanceFingerprintSha256"])

    def test_same_named_classes_in_distinct_modules_never_create_cross_module_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            for module in ("one", "two"):
                package = root / module / "java/same"
                package.mkdir(parents=True)
                (package / "Shared.java").write_text(
                    "package same; class Shared { static void ping() {} }\n", encoding="utf-8")
                (package / "Caller.java").write_text(
                    "package same; class Caller { void call() { Shared.ping(); } }\n", encoding="utf-8")
            layout = self.write_layout(root, [
                {"id": "one", "sourceRoots": ["one/java"]},
                {"id": "two", "sourceRoots": ["two/java"]},
            ])
            output = root / "snapshot.json"
            run = self.collect(root, output, layout)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(data["edges"], [])
            self.assertEqual(len(data["calls"]), 2)
            self.assertTrue(all(call["resolution"] in {"UNRESOLVED", "AMBIGUOUS"} and "target" not in call
                                for call in data["calls"]))
            self.assertEqual({row["code"]: row["count"] for row in data["limitations"]}["AMBIGUOUS_SOURCE_TYPE"], 2)

    def test_duplicate_owner_with_disjoint_methods_never_depends_on_root_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            for module in ("alpha", "omega", "consumer"):
                (root / module / "java/pkg").mkdir(parents=True)
            (root / "consumer/java/pkg/Caller.java").write_text(
                "package pkg; class Caller { void call() { Shared.ping(); } }", encoding="utf-8")
            layout = self.write_layout(root, [
                {"id": module, "sourceRoots": [module + "/java"]}
                for module in ("alpha", "omega", "consumer")
            ])
            output = root / "snapshot.json"
            for provider in ("alpha", "omega"):
                with self.subTest(provider=provider):
                    for module in ("alpha", "omega"):
                        name = "ping" if module == provider else "other"
                        (root / module / "java/pkg/Shared.java").write_text(
                            "package pkg; class Shared { static void " + name + "() {} }", encoding="utf-8")
                    run = self.collect(root, output, layout)
                    self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                    data = json.loads(output.read_text(encoding="utf-8"))
                    self.assertEqual(data["edges"], [])
                    message = next(row["message"] for row in data["limitations"] if row["code"] == "AMBIGUOUS_SOURCE_TYPE")
                    self.assertIn("qualified type name", message)
                    call, = data["calls"]
                    self.assertEqual(call["resolution"], "AMBIGUOUS")
                    self.assertEqual(call["resolutionReason"], "AMBIGUOUS_SOURCE_DECLARATION")
                    self.assertNotIn("target", call)

    def test_explicit_roots_keep_ordinary_build_and_cache_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected = root / "custom/java"
            declarations = {
                "company/build/BuildInfo.java": "package company.build; class BuildInfo { void available() {} }\n",
                "company/node_modules/Library.java": "package company.node_modules; class Library { void bundled() {} }\n",
                ".gradle/Generated.java": "class Generated { void generated() {} }\n",
                ".local/Local.java": "class Local { void captured() {} }\n",
                ".github/LocalMetadata.java": "class LocalMetadata { void ordinary() {} }\n",
                ".git/nested/GitMetadata.java": "class GitMetadata { void excluded() {} }\n",
            }
            for relative, java in declarations.items():
                path = selected / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(java, encoding="utf-8")
            layout = self.write_layout(root, [{"id": "app", "sourceRoots": ["custom/java"]}])
            output = root / "snapshot.json"
            run = self.collect(root, output, layout)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            original = output.read_bytes()
            data = json.loads(original)
            paths = [selected / path for path in declarations if not path.startswith(".git/")]
            self.assertEqual(data["metrics"]["sourceFiles"], len(paths))
            self.assertEqual({row["path"] for row in data["methods"]}, {path.relative_to(root).as_posix() for path in paths})
            frame = hashlib.sha256()
            for path in sorted(paths):
                for value in (path.relative_to(root).as_posix().encode("utf-8"), path.read_bytes()):
                    frame.update(len(value).to_bytes(8, "big"))
                    frame.update(value)
            self.assertEqual(data["service"]["sourceSha256"], frame.hexdigest())

            metadata_layout = self.write_layout(root, [{"id": "app", "sourceRoots": ["custom/java/.git/nested"]}])
            rejected = self.collect(root, output, metadata_layout)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(".git metadata", rejected.stderr)
            self.assertEqual(output.read_bytes(), original)

    def test_rejects_invalid_layouts_and_duplicate_package_paths_without_replacing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            for name in ("left", "right"):
                package = root / name / "java/sample"
                package.mkdir(parents=True)
                (package / "Same.java").write_text("package sample; class Same {}\n", encoding="utf-8")
            output = root / "snapshot.json"
            output.write_text('{"preserved":true}\n', encoding="utf-8")
            bad_layouts = [
                {"schema": "jjamtong.source-layout.v1", "modules": [{"id": "x", "sourceRoots": ["../left/java"]}]},
                {"schema": "jjamtong.source-layout.v1", "modules": [{"id": "x", "sourceRoots": ["left/java", "left/java/sample"]}]},
                {"schema": "jjamtong.source-layout.v1", "modules": [{"id": "x", "sourceRoots": ["left/java"]}], "extra": True},
                {"schema": "jjamtong.source-layout.v1", "modules": [{"id": "x", "sourceRoots": []}]},
                {"schema": "jjamtong.source-layout.v1", "modules": [{"id": "same", "sourceRoots": ["left/java"]}, {"id": "same", "sourceRoots": ["right/java"]}]},
                {"schema": "jjamtong.source-layout.v1", "modules": [{"id": "a", "sourceRoots": ["right/java"]}, {"id": "b", "sourceRoots": ["right/java"]}]},
                {"schema": "jjamtong.source-layout.v1", "modules": [{"id": "absolute", "sourceRoots": [str(root / "left/java")]}]},
            ]
            for value in bad_layouts:
                layout = root / "bad-layout.json"
                layout.write_text(json.dumps(value), encoding="utf-8")
                run = self.collect(root, output, layout)
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(output.read_text(encoding="utf-8"), '{"preserved":true}\n')
            layout.write_text(
                '{"schema":"jjamtong.source-layout.v1","modules":[],"modules":[{"id":"x","sourceRoots":["left/java"]}]}',
                encoding="utf-8",
            )
            run = self.collect(root, output, layout)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("duplicate JSON keys", run.stderr)
            self.assertEqual(output.read_text(encoding="utf-8"), '{"preserved":true}\n')
            os.symlink("left", root / "linked-left")
            linked = self.write_layout(root, [{"id": "linked", "sourceRoots": ["linked-left/java"]}])
            run = self.collect(root, output, linked)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(output.read_text(encoding="utf-8"), '{"preserved":true}\n')
            duplicate = self.write_layout(root, [{"id": "combined", "sourceRoots": ["left/java", "right/java"]}])
            run = self.collect(root, output, duplicate)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(output.read_text(encoding="utf-8"), '{"preserved":true}\n')

    @unittest.skipIf(os.sep == "\\", "Requires backslashes in native filenames")
    def test_explicit_layout_rejects_literal_backslash_path_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected = root / "chosen/src"
            package = selected / "pkg"
            package.mkdir(parents=True)
            source = "package pkg; class Alpha { void included() {} }\n"
            (package / "Alpha.java").write_text(source, encoding="utf-8")
            layout = self.write_layout(root, [{"id": "app", "sourceRoots": ["chosen/src"]}])
            output = root / "snapshot.json"
            run = self.collect(root, output, layout)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            previous = output.read_bytes()

            (selected / "pkg\\Alpha.java").write_text(source, encoding="utf-8")
            rejected = self.collect(root, output, layout)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("literal backslash", rejected.stderr)
            self.assertEqual(output.read_bytes(), previous)

    def test_rejects_selected_descendant_symlinks_without_replacing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "unrelated-app"
            source = root / "sources/alpha/java/example"
            other = root / "other/beta/java/example"
            source.mkdir(parents=True); other.mkdir(parents=True)
            (source / "Actual.java").write_text("package example; class Actual {}\n", encoding="utf-8")
            (other / "Other.java").write_text("package example; class Other {}\n", encoding="utf-8")
            layout = self.write_layout(root, [{"id": "alpha.module", "sourceRoots": ["sources/alpha/java"]}])
            output = root / "snapshot.json"
            run = self.collect(root, output, layout)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            self.assertEqual(json.loads(output.read_text())["metrics"]["sourceFiles"], 1)
            previous = output.read_bytes()
            for name, target, is_directory in (
                ("linked-dir", other, True),
                ("Linked.java", other / "Other.java", False),
                ("README-link", other / "Other.java", False),
                ("build", other, True),
                (".local", other, True),
                (".git", other, True),
            ):
                linked = source / name
                linked.symlink_to(target, target_is_directory=is_directory)
                run = self.collect(root, output, layout)
                with self.subTest(link=name):
                    self.assertNotEqual(run.returncode, 0)
                    self.assertIn("symlink", run.stderr.lower())
                    self.assertEqual(output.read_bytes(), previous)
                linked.unlink()

    def test_rejects_empty_declared_module_but_allows_empty_root_when_module_has_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "unrelated-app"
            populated = root / "alpha/source/example"
            empty_root = root / "alpha/optional"
            empty_module = root / "beta/source"
            populated.mkdir(parents=True); empty_root.mkdir(parents=True); empty_module.mkdir(parents=True)
            (populated / "Actual.java").write_text("package example; class Actual {}\n", encoding="utf-8")
            output = root / "snapshot.json"
            output.write_text('{"preserved":true}\n', encoding="utf-8")
            rejected = self.write_layout(root, [
                {"id": "alpha.module", "sourceRoots": ["alpha/source", "alpha/optional"]},
                {"id": "beta.module", "sourceRoots": ["beta/source"]},
            ])
            run = self.collect(root, output, rejected)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("module-source-unavailable", run.stderr)
            self.assertEqual(output.read_text(encoding="utf-8"), '{"preserved":true}\n')
            accepted = self.write_layout(root, [
                {"id": "alpha.module", "sourceRoots": ["alpha/source", "alpha/optional"]},
            ])
            run = self.collect(root, output, accepted)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(["alpha.module"], [module["id"] for module in data["modules"]])
            self.assertEqual(1, data["modules"][0]["sourceFiles"])


if __name__ == "__main__":
    unittest.main()
