"""Contract tests for bounded Spring source-declaration evidence.

The fixtures intentionally contain only Java source.  They do not compile or run a
target application and they do not require Spring classes on the classpath.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[3]
JAVA_HOME = Path(os.environ.get(
    "JJAMTONG_TEST_JAVA_HOME",
    "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home",
))


@unittest.skipUnless((JAVA_HOME / "bin" / "javac").is_file(),
                     "An explicit JDK 21 installation is required")
class SpringInjectionDeclarationTests(unittest.TestCase):
    def collect(self, root: Path, output: Path, layout: Path | None = None) -> dict:
        run = subprocess.run(
            [sys.executable, "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
             "--output", str(output), "--java-home", str(JAVA_HOME)]
            + (["--module-layout", str(layout)] if layout else []),
            cwd=REPO, text=True, capture_output=True, timeout=80,
        )
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        return json.loads(output.read_text(encoding="utf-8"))

    def write_layout(self, root: Path, modules: list[dict]) -> Path:
        layout = root / "source-layout.json"
        layout.write_text(json.dumps({"schema": "jjamtong.source-layout.v1", "modules": modules}),
                          encoding="utf-8")
        return layout

    def injection(self, snapshot: dict) -> dict:
        evidence = snapshot["springInjection"]
        self.assertEqual(evidence["schema"], "jjamtong.spring-injection-declarations.v1")
        self.assertEqual(evidence["policy"], "source-declarations-only.v1")
        self.assertTrue(evidence["limitations"])
        return evidence

    def test_retains_constructor_and_factory_parameter_order_with_owner_provenance(self):
        """Raw parameter declarations preserve their source position, not bean selection."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            package = root / "edge/src/main/java/example"
            package.mkdir(parents=True)
            (package / "Wiring.java").write_text('''package example;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Profile;
@Profile({"edge"}) class Wiring {
  Wiring(@Qualifier("primary") String first, java.time.Clock second) {}
  @Bean @Profile("worker") String build(java.time.Clock clock, @Qualifier("fallback") String name) { return name; }
}
''', encoding="utf-8")
            data = self.collect(root, root / "snapshot.json")
            evidence = self.injection(data)
            self.assertEqual(evidence["status"], "DECLARATIONS_ONLY")
            records = evidence["records"]
            self.assertEqual([(record["kind"], record["parameterIndex"]) for record in records], [
                ("constructor_parameter", 0), ("constructor_parameter", 1),
                ("bean_factory_parameter", 0), ("bean_factory_parameter", 1),
            ])
            methods = {method["id"]: method for method in data["methods"]}
            self.assertEqual([methods[record["consumerRef"]]["name"] for record in records],
                             ["<init>", "<init>", "build", "build"])
            self.assertEqual([record["requestedType"] for record in records], [
                "java.lang.String", "java.time.Clock", "java.time.Clock", "java.lang.String",
            ])
            self.assertEqual([record["qualifier"] for record in records], [
                {"status": "LITERAL", "value": "primary", "reasonCodes": []},
                {"status": "ABSENT", "value": None, "reasonCodes": []},
                {"status": "ABSENT", "value": None, "reasonCodes": []},
                {"status": "LITERAL", "value": "fallback", "reasonCodes": []},
            ])
            for record in records:
                self.assertEqual(record["status"], "DECLARED")
                self.assertEqual(record["provenance"], {
                    "kind": "source", "ref": record["id"], "path": record["path"], "line": record["line"],
                })
                self.assertEqual(len(record["id"]), 64)
            self.assertEqual(records[0]["profileDeclarations"][0]["scope"], "type")
            self.assertEqual(records[2]["profileDeclarations"], [
                {"scope": "type", "status": "LITERAL", "values": ["edge"],
                 "provenance": {"kind": "source", "ref": records[2]["id"],
                                "path": records[2]["path"], "line": 5}},
                {"scope": "callable", "status": "LITERAL", "values": ["worker"],
                 "provenance": {"kind": "source", "ref": records[2]["id"],
                                "path": records[2]["path"], "line": 7}},
            ])

    def test_recognizes_only_explicit_or_fully_qualified_spring_factory_annotations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            package = root / "src/main/java/example"
            package.mkdir(parents=True)
            (package / "Annotations.java").write_text('''package example;
import org.springframework.context.annotation.Bean;
import local.lookalike.Bean;
import org.springframework.context.annotation.*;
@interface Bean {}
class Annotations {
  @Bean String wildcardOrLocal(String ignored) { return ignored; }
  @not.spring.Bean String foreign(String ignored) { return ignored; }
  @org.springframework.context.annotation.Bean String qualified(String accepted) { return accepted; }
}
''', encoding="utf-8")
            lookalike = package / "local/lookalike"
            lookalike.mkdir(parents=True)
            (lookalike / "Bean.java").write_text(
                "package local.lookalike; public @interface Bean {}\n", encoding="utf-8")
            evidence = self.injection(self.collect(root, root / "snapshot.json"))
            factories = [record for record in evidence["records"]
                         if record["kind"] == "bean_factory_parameter"]
            self.assertEqual(len(factories), 1)
            self.assertEqual(factories[0]["requestedType"], "java.lang.String")
            self.assertEqual(evidence["status"], "PARTIAL")
            self.assertTrue(evidence["diagnostics"])

    def test_keeps_dynamic_qualifier_and_profile_values_unknown_without_serializing_expression(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            package = root / "src/main/java/example"
            package.mkdir(parents=True)
            secret = "credential-must-not-leak"
            (package / "Dynamic.java").write_text(f'''package example;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.Profile;
@Profile(Env.PROFILE + "{secret}") class Dynamic {{
  Dynamic(@Qualifier(Env.QUALIFIER + "{secret}") String value) {{}}
}}
class Env {{ static final String PROFILE = "x"; static final String QUALIFIER = "y"; }}
''', encoding="utf-8")
            data = self.collect(root, root / "snapshot.json")
            evidence = self.injection(data)
            record = evidence["records"][0]
            self.assertEqual(evidence["status"], "PARTIAL")
            self.assertEqual(record["status"], "PARTIAL")
            self.assertEqual(record["qualifier"]["status"], "UNRESOLVED")
            self.assertIsNone(record["qualifier"]["value"])
            self.assertEqual(record["profileDeclarations"][0]["status"], "UNRESOLVED")
            self.assertEqual(record["profileDeclarations"][0]["values"], [])
            self.assertTrue(record["reasonCodes"])
            self.assertNotIn(secret, json.dumps(evidence, ensure_ascii=False))

    def test_factory_identity_is_independent_of_other_annotations_imports_and_unrelated_types(self):
        sources = {
            "foreign_annotation_first": """package example;
class Wiring {
  @foreign.Bean @org.springframework.context.annotation.Bean
  String make(String value) { return value; }
}
""",
            "explicit_import_with_matching_wildcard": """package example;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.*;
class Wiring { @Bean String make(String value) { return value; } }
""",
            "unrelated_nested_type": """package example;
import org.springframework.context.annotation.Bean;
class Wiring { @Bean String make(String value) { return value; } }
class Other { @interface Bean {} }
""",
        }
        for name, source in sources.items():
            with self.subTest(shape=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "app"
                package = root / "custom/component/source/example"
                package.mkdir(parents=True)
                (package / "Wiring.java").write_text(source, encoding="utf-8")
                layout = self.write_layout(root, [{
                    "id": "independent.component", "sourceRoots": ["custom/component/source"],
                }])
                data = self.collect(root, root / "snapshot.json", layout)
                evidence = self.injection(data)
                self.assertEqual("DECLARATIONS_ONLY", evidence["status"])
                self.assertEqual(1, len(evidence["records"]))
                record = evidence["records"][0]
                self.assertEqual("bean_factory_parameter", record["kind"])
                self.assertEqual("java.lang.String", record["requestedType"])
                self.assertEqual("independent.component", record["module"])
                methods = {method["id"]: method for method in data["methods"]}
                self.assertEqual("make", methods[record["consumerRef"]]["name"])

    def test_marks_unresolved_parameter_type_partial_and_preserves_source_spelling(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            package = root / "src/main/java/example"
            package.mkdir(parents=True)
            (package / "Unknown.java").write_text('''package example;
class Unknown { Unknown(OutsideDependency dependency) {} }
''', encoding="utf-8")
            evidence = self.injection(self.collect(root, root / "snapshot.json"))
            record = evidence["records"][0]
            self.assertEqual(evidence["status"], "PARTIAL")
            self.assertEqual(record["requestedType"], "OutsideDependency")
            self.assertEqual(record["typeEvidence"], "SOURCE_SPELLING_ONLY")
            self.assertEqual(record["status"], "PARTIAL")
            self.assertTrue(record["reasonCodes"])

    def test_varargs_parameter_types_retain_their_array_semantics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            package = root / "src/main/java/sample"
            package.mkdir(parents=True)
            (package / "Assembly.java").write_text('''package sample;
class Assembly {
  Assembly(String[] names, int... indexes) {}
  @org.springframework.context.annotation.Bean
  String make(java.time.Clock[] clocks, long... values) { return "ok"; }
}
''', encoding="utf-8")
            data = self.collect(root, root / "snapshot.json")
            evidence = self.injection(data)
            self.assertEqual("DECLARATIONS_ONLY", evidence["status"])
            constructors = [r for r in evidence["records"] if r["kind"] == "constructor_parameter"]
            factories = [r for r in evidence["records"] if r["kind"] == "bean_factory_parameter"]
            self.assertEqual(["java.lang.String[]", "int[]"], [r["requestedType"] for r in constructors])
            self.assertEqual(["java.time.Clock[]", "long[]"], [r["requestedType"] for r in factories])

    def test_inherited_annotation_names_require_source_hierarchy_evidence(self):
        cases = {
            "known_parent_without_shadow": ("class Parent {}", 1, "DECLARATIONS_ONLY"),
            "inherited_lookalike": ("class Parent { @interface Bean {} }", 0, "PARTIAL"),
            "unknown_parent": ("", 0, "PARTIAL"),
        }
        for name, (parent, count, status) in cases.items():
            with self.subTest(shape=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "app"
                package = root / "src/main/java/sample"
                package.mkdir(parents=True)
                (package / "Assembly.java").write_text(
                    "package sample; import org.springframework.context.annotation.Bean; "
                    + parent + " class Assembly extends Parent { "
                    + "@Bean String make(String value) { return value; } }", encoding="utf-8")
                evidence = self.injection(self.collect(root, root / "snapshot.json"))
                self.assertEqual(status, evidence["status"])
                self.assertEqual(count, len(evidence["records"]))

    def test_uses_distinct_record_ids_for_same_fqn_in_different_logical_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            for module in ("left", "right"):
                package = root / module / "unusual/source/duplicate"
                package.mkdir(parents=True)
                (package / "Service.java").write_text(
                    "package duplicate; class Service { Service(String value) {} }\n", encoding="utf-8")
            layout = self.write_layout(root, [
                {"id": "moved.right", "sourceRoots": ["right/unusual/source"]},
                {"id": "split.left", "sourceRoots": ["left/unusual/source"]},
            ])
            records = self.injection(self.collect(root, root / "snapshot.json", layout))["records"]
            self.assertEqual([(record["module"], record["className"]) for record in records], [
                ("moved.right", "duplicate.Service"), ("split.left", "duplicate.Service"),
            ])
            self.assertEqual(len({record["id"] for record in records}), 2)
            self.assertEqual(len({record["consumerRef"] for record in records}), 2)

    def test_tracks_add_change_and_delete_of_selected_source_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            package = root / "relocated/code/sample"
            package.mkdir(parents=True)
            first = package / "First.java"
            first.write_text("package sample; class First { First(String value) {} }\n", encoding="utf-8")
            layout = self.write_layout(root, [{"id": "moved.module", "sourceRoots": ["relocated/code"]}])
            before = self.injection(self.collect(root, root / "before.json", layout))["records"]
            second = package / "Second.java"
            second.write_text("package sample; class Second { Second(java.time.Clock value) {} }\n", encoding="utf-8")
            added = self.injection(self.collect(root, root / "added.json", layout))["records"]
            first.write_text("package sample; class First { First(java.time.Instant value) {} }\n", encoding="utf-8")
            changed = self.injection(self.collect(root, root / "changed.json", layout))["records"]
            second.unlink()
            deleted = self.injection(self.collect(root, root / "deleted.json", layout))["records"]
            self.assertEqual([record["path"] for record in before], ["relocated/code/sample/First.java"])
            self.assertEqual({record["path"] for record in added}, {
                "relocated/code/sample/First.java", "relocated/code/sample/Second.java",
            })
            self.assertEqual(next(record["requestedType"] for record in changed
                                  if record["path"].endswith("First.java")), "java.time.Instant")
            self.assertEqual([record["path"] for record in deleted], ["relocated/code/sample/First.java"])

    def test_parse_failure_exposes_a_partial_boundary_without_fabricated_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            package = root / "src/main/java/example"
            package.mkdir(parents=True)
            (package / "Broken.java").write_text(
                "package example; class Broken { Broken(String value) {", encoding="utf-8")
            evidence = self.injection(self.collect(root, root / "snapshot.json"))
            self.assertEqual(evidence["status"], "PARTIAL")
            self.assertEqual(evidence["records"], [])
            self.assertTrue(any(diagnostic["path"] == "src/main/java/example/Broken.java"
                                for diagnostic in evidence["diagnostics"]))


if __name__ == "__main__":
    unittest.main()
