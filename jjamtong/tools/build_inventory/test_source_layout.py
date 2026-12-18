"""Evaluated source-root bridge contracts using temporary projects only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from jjamtong.tools.build_inventory.source_layout import SCHEMA, to_source_layout
from jjamtong.tools.service_analysis.collect import module_layout


REPO = Path(__file__).resolve().parents[3]
JAVA_HOME = Path(os.environ.get("JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"))


class SourceLayoutBridgeTests(unittest.TestCase):
    def declaration(self, modules):
        return {"schema": SCHEMA, "modules": modules}

    @staticmethod
    def selected(modules):
        return {"modules": modules}

    @staticmethod
    def source_set(name, directories, status="complete"):
        return {"name": name, "status": status, "directories": [
            {"path": path, "origin": "owner-evaluated-gradle"} for path in directories
        ]}

    def bridge_and_consume(self, root, declaration, selection):
        layout = to_source_layout(declaration, selection, root)
        path = root / "bridge-layout.json"
        path.write_text(json.dumps(layout), encoding="utf-8")
        return layout, module_layout(path, root)

    def test_root_nested_relocated_generated_and_custom_roots_are_explicitly_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "checkout"; root.mkdir()
            paths = ["root-code", "nested/api/source", "relocated/owned/gen", "relocated/owned/custom"]
            for path in paths:
                (root / path).mkdir(parents=True)
            declaration = self.declaration([
                {"id": "root", "sourceSets": [self.source_set("main", ["root-code"])]},
                {"id": "api", "sourceSets": [self.source_set("main", ["nested/api/source"])]},
                {"id": "moved", "sourceSets": [
                    self.source_set("generated", ["relocated/owned/gen"]),
                    self.source_set("custom", ["relocated/owned/custom"]),
                ]},
            ])
            layout, consumed = self.bridge_and_consume(root, declaration, self.selected([
                {"id": "moved", "sourceSets": ["custom", "generated"]},
                {"id": "root", "sourceSets": ["main"]},
                {"id": "api", "sourceSets": ["main"]},
            ]))
            self.assertEqual(layout, consumed)
            self.assertEqual(["api", "moved", "root"], [item["id"] for item in layout["modules"]])
            self.assertEqual(["relocated/owned/custom", "relocated/owned/gen"], layout["modules"][1]["sourceRoots"])

    def test_statuses_and_omitted_or_ambiguous_selection_never_guess_conventional_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "checkout"; (root / "src/main/java").mkdir(parents=True)
            declaration = self.declaration([{"id": "app", "sourceSets": [
                self.source_set("partial", [], "partial"), self.source_set("unknown", [], "unknown"),
                self.source_set("unresolved", [], "unresolved"), self.source_set("custom", ["src/main/java"]),
            ]}])
            for selection, message in [
                (self.selected([{"id": "app", "sourceSets": ["partial"]}]), "not complete"),
                (self.selected([{"id": "app", "sourceSets": ["unknown"]}]), "not complete"),
                (self.selected([{"id": "app", "sourceSets": ["unresolved"]}]), "not complete"),
                (self.selected([{"id": "app", "sourceSets": ["missing"]}]), "unknown"),
                ({"modules": []}, "requires"),
                (self.selected([{"id": "app", "sourceSets": ["custom"]}, {"id": "app", "sourceSets": ["custom"]}]), "ambiguous"),
            ]:
                with self.subTest(selection=selection):
                    with self.assertRaisesRegex(ValueError, message):
                        to_source_layout(declaration, selection, root)

    def test_caller_root_and_ancestor_symlinks_are_rejected_before_resolution(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            real = base / "real"; (real / "checkout/code").mkdir(parents=True)
            (base / "root-alias").symlink_to(real / "checkout", target_is_directory=True)
            (base / "ancestor-alias").symlink_to(real, target_is_directory=True)
            declaration = self.declaration([{"id": "component", "sourceSets": [self.source_set("custom", ["code"])]}])
            selection = self.selected([{"id": "component", "sourceSets": ["custom"]}])
            for root in (base / "root-alias", base / "ancestor-alias/checkout"):
                with self.subTest(root=root):
                    with self.assertRaisesRegex(ValueError, "symlink"):
                        to_source_layout(declaration, selection, root)

    def test_escapes_symlinks_duplicates_and_overlap_are_non_successful(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "checkout"; root.mkdir()
            (root / "one/code/child").mkdir(parents=True); (root / "two/code").mkdir(parents=True)
            outside = Path(directory) / "outside"; outside.mkdir()
            (root / "linked").symlink_to(outside, target_is_directory=True)
            cases = [
                ([self.source_set("main", ["../outside"])], "traverse"),
                ([self.source_set("main", ["linked"])], "symlink"),
                ([self.source_set("main", ["one/code", "one/code/child"])], "overlap"),
                ([self.source_set("main", ["one/code"]), self.source_set("other", ["one/code"])], "duplicate"),
            ]
            for source_sets, message in cases:
                with self.subTest(message=message):
                    declaration = self.declaration([{"id": "app", "sourceSets": source_sets}])
                    with self.assertRaisesRegex(ValueError, message):
                        to_source_layout(declaration, self.selected([{"id": "app", "sourceSets": [item["name"] for item in source_sets]}]), root)

    def test_bridge_rejects_scm_metadata_roots_before_emitting_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "inputs/.git/code").mkdir(parents=True)
            selection = self.selected([{"id": "app", "sourceSets": ["custom"]}])
            paths = ["inputs/.git/code"]
            if (root / "inputs/.GIT/code").is_dir():
                paths.append("inputs/.GIT/code")
            for path in paths:
                with self.subTest(path=path):
                    declaration = self.declaration([
                        {"id": "app", "sourceSets": [self.source_set("custom", [path])]},
                    ])
                    with self.assertRaisesRegex(ValueError, r"\.git metadata"):
                        to_source_layout(declaration, selection, root)

    def test_source_directory_aliases_cannot_duplicate_or_overlap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "moved/src/extra").mkdir(parents=True)
            if not (root / "MOVED/SRC").is_dir():
                self.skipTest("Requires filesystem directory aliases for case variants")
            selection = self.selected([
                {"id": "normal", "sourceSets": ["custom"]},
                {"id": "aliased", "sourceSets": ["generated"]},
            ])
            for alias in ("MOVED/SRC", "MOVED/SRC/extra"):
                with self.subTest(alias=alias):
                    declaration = self.declaration([
                        {"id": "aliased", "sourceSets": [self.source_set("generated", [alias])]},
                        {"id": "normal", "sourceSets": [self.source_set("custom", ["moved/src"])]},
                    ])
                    with self.assertRaisesRegex(ValueError, "duplicate or overlap"):
                        to_source_layout(declaration, selection, root)

    @unittest.skipUnless((JAVA_HOME / "bin" / "javac").is_file(), "An explicit JDK 21 installation is required")
    def test_existing_collector_reads_bridge_output_for_structurally_varied_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "checkout"; root.mkdir()
            sources = {
                "root-code/rootpkg/Root.java": "package rootpkg; class Root { void root() {} }\n",
                "nested/api/source/apipkg/Api.java": "package apipkg; class Api { void api() {} }\n",
                "relocated/owned/gen/genpkg/Generated.java": "package genpkg; class Generated { void generated() {} }\n",
                "relocated/owned/custom/custompkg/Custom.java": "package custompkg; class Custom { void custom() {} }\n",
            }
            for relative, content in sources.items():
                target = root / relative; target.parent.mkdir(parents=True, exist_ok=True); target.write_text(content, encoding="utf-8")
            declaration = self.declaration([
                {"id": "root", "sourceSets": [self.source_set("main", ["root-code"])]},
                {"id": "api", "sourceSets": [self.source_set("main", ["nested/api/source"])]},
                {"id": "moved", "sourceSets": [
                    self.source_set("generated", ["relocated/owned/gen"]),
                    self.source_set("custom", ["relocated/owned/custom"]),
                ]},
            ])
            layout = to_source_layout(declaration, self.selected([
                {"id": "root", "sourceSets": ["main"]},
                {"id": "api", "sourceSets": ["main"]},
                {"id": "moved", "sourceSets": ["generated", "custom"]},
            ]), root)
            layout_path = root / "bridge-layout.json"; layout_path.write_text(json.dumps(layout), encoding="utf-8")
            output = root / "snapshot.json"
            run = subprocess.run([
                sys.executable, "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
                "--output", str(output), "--java-home", str(JAVA_HOME), "--module-layout", str(layout_path),
            ], cwd=REPO, text=True, capture_output=True, timeout=80)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(["api", "moved", "root"], [item["id"] for item in snapshot["modules"]])
            self.assertEqual(layout, snapshot["provenance"]["sourceLayout"])
            self.assertEqual({"api", "moved", "root"}, {item["module"] for item in snapshot["methods"]})


if __name__ == "__main__":
    unittest.main()
