from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from experiments.callgraph_spring.source_input import adapt


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def snapshot(records: list[dict], status: str = "DECLARATIONS_ONLY") -> dict:
    return {"schema": "jjamtong.service-source.v1", "service": {"revision": "rev-a", "sourceSha256": "source-a", "artifact": "not-linked"}, "springInjection": {"schema": "jjamtong.spring-injection-declarations.v1", "policy": "source-declarations-only.v1", "status": status, "records": records}}


def explicit(source: dict, profiles: bool = True, candidates: list[dict] | None = None,
             module_id: str | None = None, api_declaration_ref: str | None = None,
             source_root_bindings: list[dict] | None = None) -> dict:
    service = source["service"]
    first = source["springInjection"]["records"][0]
    qualifier = first.get("qualifier", {}).get("value")
    default_candidates = [{"ref": "bean", "provided_type": first["requestedType"], "qualifier": qualifier, "profiles": ["live"], "provenance": {"kind": "configuration", "ref": "cfg"}}]
    selected_module = module_id or first["module"]
    bindings = source_root_bindings if source_root_bindings is not None else [{"source_root_ref": "root", "module_id": selected_module, "path_prefix": "edge/src/main/java"}]
    return {"id": "adapter-case", "source_snapshot_sha256": digest(source), "source_sha256": service["sourceSha256"], "source_root_bindings": bindings, "input_identity": {"build": {"source_revision": service["revision"], "artifact": "explicit-artifact"}, "module": {"id": selected_module, "layout": {"kind": "nested-module", "parent_module_ref": "parent", "source_roots": ["root"]}}, "api_root": {"declaration_ref": api_declaration_ref or first["consumerRef"], "source_root_ref": "root"}, "configuration": {"provided_refs": ["cfg"], "mappings": [{"configuration_ref": "cfg", "source_root_ref": "root"}]}, "profiles": {"provided": profiles, "active": ["live"]}}, "candidate_declarations": candidates if candidates is not None else default_candidates}


def constructor(**overrides: object) -> dict:
    record = {"kind": "constructor_parameter", "consumerRef": "consumer", "parameterIndex": 0, "requestedType": "Port", "typeEvidence": "RESOLVED_TYPE", "qualifier": {"status": "LITERAL", "value": "main"}, "profileDeclarations": [], "module": "moved", "path": "edge/src/main/java/example/Wiring.java", "line": 7, "provenance": {"kind": "source", "ref": "source-1", "path": "edge/src/main/java/example/Wiring.java", "line": 7}, "status": "DECLARED"}
    record.update(overrides)
    return record


class SourceInputAdapterTests(unittest.TestCase):
    def assert_invalid_selection_input(self, source: dict, input_data: dict) -> None:
        result = adapt(source, input_data)
        self.assertFalse(result["valid"], result)
        self.assertEqual(result["status"], "invalid")
        self.assertNotIn("case", result)

    def test_factory_and_constructor_shape_connects_to_existing_validator(self):
        source = snapshot([constructor(), {**constructor(kind="bean_factory_parameter", consumerRef="factory", parameterIndex=1), "provenance": {"kind": "source", "ref": "source-2", "path": "edge/src/main/java/example/Wiring.java", "line": 7}}])
        constructor_result = adapt(source, explicit(source))
        factory_result = adapt(source, explicit(source, api_declaration_ref="factory"))
        self.assertTrue(constructor_result["valid"], constructor_result)
        self.assertTrue(factory_result["valid"], factory_result)
        self.assertEqual(constructor_result["status"], "resolved")
        self.assertEqual(factory_result["case"]["declaration_evidence"][0]["kind"], "bean_factory_method_parameters")
        self.assertEqual(factory_result["case"]["runtime_evidence"], [])

    @unittest.skipUnless(Path(os.environ.get("JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"), "bin", "javac").is_file(), "JDK 21 is required")
    def test_actual_java_collection_then_adapter_then_validator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "relocated"
            source = root / "edge/src/main/java/example/Wiring.java"
            source.parent.mkdir(parents=True)
            source.write_text("""package example;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.Bean;
class Wiring { Wiring(@Qualifier(\"main\") java.time.Clock clock) {} @Bean String make(@Qualifier(\"main\") java.time.Clock clock) { return \"x\"; } }
""", encoding="utf-8")
            output = root / "snapshot.json"
            run = subprocess.run([sys.executable, "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root), "--output", str(output), "--java-home", os.environ.get("JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home")], cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=80)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            collected = json.loads(output.read_text(encoding="utf-8"))
            first = collected["springInjection"]["records"][0]
            input_data = explicit(collected, module_id=first["module"], api_declaration_ref=first["consumerRef"], source_root_bindings=[{"source_root_ref": "root", "module_id": first["module"], "path_prefix": "edge/src/main/java"}])
            result = adapt(collected, input_data)
            self.assertTrue(result["valid"], result)
            self.assertEqual(result["status"], "resolved")
            evidence = result["case"]["declaration_evidence"][0]
            self.assertEqual(evidence["module"], first["module"])
            self.assertEqual(evidence["provenance"]["path"], first["provenance"]["path"])
            explicit_input = root / "explicit.json"
            explicit_input.write_text(json.dumps(input_data), encoding="utf-8")
            cli = subprocess.run([sys.executable, "-m", "experiments.callgraph_spring.source_input", str(output), str(explicit_input)], cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=80)
            self.assertEqual(cli.returncode, 0, cli.stderr[-2000:])
            self.assertEqual(json.loads(cli.stdout)["status"], "resolved")

    def test_partial_dynamic_qualifier_never_selects_a_candidate(self):
        source = snapshot([constructor(status="PARTIAL", qualifier={"status": "UNRESOLVED", "value": None})], "PARTIAL")
        result = adapt(source, explicit(source))
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["status"], "unsupported")
        self.assertNotIn("selected_declaration_ref", result["case"]["resolution"])

    def test_missing_profiles_and_candidate_conflict_are_distinct_non_successes(self):
        source = snapshot([constructor()])
        missing = adapt(source, explicit(source, profiles=False))
        conflict = adapt(source, explicit(source, candidates=[
            {"ref": "one", "provided_type": "Port", "qualifier": "main", "profiles": ["live"], "provenance": {"kind": "configuration", "ref": "cfg"}},
            {"ref": "two", "provided_type": "Port", "qualifier": "main", "profiles": ["live"], "provenance": {"kind": "configuration", "ref": "cfg"}},
        ]))
        self.assertEqual((missing["status"], conflict["status"]), ("missing", "ambiguous"))
        self.assertTrue(missing["valid"], missing)
        self.assertTrue(conflict["valid"], conflict)

    def test_mismatched_snapshot_revision_or_source_bytes_is_invalid(self):
        source = snapshot([constructor()])
        changed = copy.deepcopy(explicit(source))
        changed["input_identity"]["build"]["source_revision"] = "rev-b"
        result = adapt(source, changed)
        self.assertFalse(result["valid"])
        self.assertEqual(result["status"], "invalid")
        self.assertIn("source-revision-mismatch", [reason["code"] for reason in result["reasons"]])

    def test_malformed_selection_shapes_are_invalid_before_candidate_selection(self):
        source = snapshot([constructor()])
        cases: list[tuple[str, object, object]] = [
            ("configuration-list", "configuration", []),
            ("configuration-null", "configuration", None),
            ("mappings-object", "mappings", {}),
            ("mappings-items", "mappings", [[], {}]),
            ("candidates-object", "candidate_declarations", {}),
            ("candidate-ref-list", "ref", []),
            ("candidate-ref-object", "ref", {}),
            ("candidate-ref-number", "ref", 1),
            ("candidate-ref-empty", "ref", ""),
            ("candidate-profiles-object", "profiles", {}),
            ("candidate-profiles-item", "profiles", ["live", {}]),
            ("candidate-provenance-list", "provenance", []),
            ("candidate-provenance-ref-list", "provenance", {"kind": "configuration", "ref": []}),
        ]
        for label, field, value in cases:
            with self.subTest(label=label):
                input_data = explicit(source)
                if field == "configuration":
                    input_data["input_identity"][field] = value
                elif field == "mappings":
                    input_data["input_identity"]["configuration"][field] = value
                elif field == "candidate_declarations":
                    input_data[field] = value
                else:
                    input_data["candidate_declarations"][0][field] = value
                self.assert_invalid_selection_input(source, input_data)

    def test_contract_rejection_never_returns_resolved_or_selected_evidence(self):
        source = snapshot([constructor()])
        cases = [
            ("missing-case-id", lambda data: data.pop("id")),
            ("missing-build-artifact", lambda data: data["input_identity"]["build"].pop("artifact")),
            ("malformed-module-layout", lambda data: data["input_identity"]["module"].__setitem__("layout", [])),
        ]
        for label, mutate in cases:
            with self.subTest(label=label):
                data = explicit(source)
                mutate(data)
                self.assert_invalid_selection_input(source, data)

    def test_cli_returns_json_invalid_for_malformed_selection_input(self):
        source = snapshot([constructor()])
        cases = [
            ("missing-case-id", lambda data: data.pop("id")),
            ("missing-build-artifact", lambda data: data["input_identity"]["build"].pop("artifact")),
            ("malformed-module-layout", lambda data: data["input_identity"]["module"].__setitem__("layout", [])),
            ("configuration-list", lambda input_data: input_data["input_identity"].__setitem__("configuration", [])),
            ("mappings-items", lambda input_data: input_data["input_identity"]["configuration"].__setitem__("mappings", [[]])),
            ("candidates-object", lambda input_data: input_data.__setitem__("candidate_declarations", {})),
            ("candidate-ref-list", lambda input_data: input_data["candidate_declarations"][0].__setitem__("ref", [])),
            ("candidate-ref-object", lambda input_data: input_data["candidate_declarations"][0].__setitem__("ref", {})),
            ("candidate-ref-number", lambda input_data: input_data["candidate_declarations"][0].__setitem__("ref", 1)),
            ("candidate-ref-empty", lambda input_data: input_data["candidate_declarations"][0].__setitem__("ref", "")),
            ("candidate-profiles-object", lambda input_data: input_data["candidate_declarations"][0].__setitem__("profiles", {})),
            ("candidate-provenance-list", lambda input_data: input_data["candidate_declarations"][0].__setitem__("provenance", [])),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = root / "snapshot.json"
            source_path.write_text(json.dumps(source), encoding="utf-8")
            for label, mutate in cases:
                with self.subTest(label=label):
                    input_data = explicit(source)
                    mutate(input_data)
                    explicit_path = root / (label + ".json")
                    explicit_path.write_text(json.dumps(input_data), encoding="utf-8")
                    run = subprocess.run(
                        [sys.executable, "-m", "experiments.callgraph_spring.source_input", str(source_path), str(explicit_path)],
                        cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=30,
                    )
                    self.assertEqual(run.returncode, 1, run.stderr)
                    result = json.loads(run.stdout)
                    self.assertEqual((result["valid"], result["status"]), (False, "invalid"))
                    self.assertNotIn("case", result)

    def test_malformed_raw_status_shapes_remain_structured_non_successes(self):
        cases = [
            ("injection-status-list", lambda source: source["springInjection"].__setitem__("status", [])),
            ("injection-status-object", lambda source: source["springInjection"].__setitem__("status", {})),
            ("qualifier-status-list", lambda source: source["springInjection"]["records"][0]["qualifier"].__setitem__("status", [])),
            ("qualifier-status-object", lambda source: source["springInjection"]["records"][0]["qualifier"].__setitem__("status", {})),
        ]
        for label, mutate in cases:
            with self.subTest(label=label):
                source = snapshot([constructor()])
                mutate(source)
                result = adapt(source, explicit(source))
                self.assertEqual(result["status"], "unsupported", result)
                self.assertNotIn("selected_declaration_ref", result["case"]["resolution"])

    def test_cli_returns_json_for_malformed_raw_status_shapes(self):
        source = snapshot([constructor()])
        source["springInjection"]["records"][0]["qualifier"]["status"] = []
        input_data = explicit(source)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = root / "snapshot.json"
            explicit_path = root / "explicit.json"
            source_path.write_text(json.dumps(source), encoding="utf-8")
            explicit_path.write_text(json.dumps(input_data), encoding="utf-8")
            run = subprocess.run(
                [sys.executable, "-m", "experiments.callgraph_spring.source_input", str(source_path), str(explicit_path)],
                cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=30,
            )
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result["status"], "unsupported")
        self.assertNotIn("selected_declaration_ref", result["case"]["resolution"])

    def test_candidate_requires_its_own_configuration_mapping_to_the_api_root(self):
        source = snapshot([constructor()])
        input_data = explicit(source, candidates=[
            {"ref": "bean", "provided_type": "Port", "qualifier": "main", "profiles": ["live"], "provenance": {"kind": "configuration", "ref": "cfg-unmapped"}},
        ])
        input_data["input_identity"]["configuration"] = {
            "provided_refs": ["cfg", "cfg-unmapped"],
            "mappings": [{"configuration_ref": "cfg", "source_root_ref": "root"}],
        }
        result = adapt(source, input_data)
        self.assertTrue(result["valid"], result)
        self.assertEqual((result["status"], result["case"]["resolution"]["reason"]["code"]), ("unsupported", "candidate-configuration-does-not-cover-api-root"))

    def test_source_profiles_are_only_applicable_as_active_plain_literals(self):
        source = snapshot([constructor(profileDeclarations=[{
            "scope": "type", "status": "LITERAL", "values": ["prod"],
            "provenance": {"kind": "source", "ref": "source-1", "path": "edge/src/main/java/example/Wiring.java", "line": 3},
        }])])
        active_input = explicit(source)
        active_input["input_identity"]["profiles"]["active"] = ["prod"]
        active_input["candidate_declarations"][0]["profiles"] = ["prod"]
        active = adapt(source, active_input)
        self.assertTrue(active["valid"], active)
        self.assertEqual(active["status"], "resolved")

        inactive = adapt(source, explicit(source))
        self.assertTrue(inactive["valid"], inactive)
        self.assertEqual((inactive["status"], inactive["case"]["resolution"]["reason"]["code"]), ("unsupported", "source-profile-not-active"))

        source["springInjection"]["records"][0]["profileDeclarations"][0]["values"] = ["!prod"]
        nonliteral = adapt(source, explicit(source))
        self.assertTrue(nonliteral["valid"], nonliteral)
        self.assertEqual((nonliteral["status"], nonliteral["case"]["resolution"]["reason"]["code"]), ("unsupported", "unsupported-source-profile-declaration"))

    def test_only_complete_source_declarations_bind_exact_api_and_module_provenance(self):
        source = snapshot([constructor()])
        non_source = copy.deepcopy(source)
        non_source["springInjection"]["policy"] = "runtime-inferred.v1"
        result = adapt(non_source, explicit(non_source))
        self.assertTrue(result["valid"], result)
        self.assertEqual((result["status"], result["case"]["resolution"]["reason"]["code"]), ("unsupported", "unsupported-source-policy"))

        wrong_module = adapt(source, explicit(source, module_id="other-module"))
        self.assertTrue(wrong_module["valid"], wrong_module)
        self.assertEqual((wrong_module["status"], wrong_module["case"]["resolution"]["reason"]["code"]), ("unsupported", "source-record-outside-module"))

        wrong_api = adapt(source, explicit(source, api_declaration_ref="another-api"))
        self.assertTrue(wrong_api["valid"], wrong_api)
        self.assertEqual((wrong_api["status"], wrong_api["case"]["resolution"]["reason"]["code"]), ("unsupported", "source-record-outside-api-root"))

        outside_path = copy.deepcopy(source)
        outside_path["springInjection"]["records"][0]["path"] = "/another-root/Wiring.java"
        outside_path["springInjection"]["records"][0]["provenance"]["path"] = "/another-root/Wiring.java"
        outside_path_result = adapt(outside_path, explicit(outside_path))
        self.assertTrue(outside_path_result["valid"], outside_path_result)
        self.assertEqual((outside_path_result["status"], outside_path_result["case"]["resolution"]["reason"]["code"]), ("unsupported", "malformed-source-declaration"))

        resolved = adapt(source, explicit(source))
        self.assertTrue(resolved["valid"], resolved)
        self.assertEqual(resolved["case"]["declaration_evidence"][0]["provenance"], source["springInjection"]["records"][0]["provenance"])

    def test_source_root_binding_is_explicit_unambiguous_and_component_scoped(self):
        source = snapshot([constructor()])
        missing = explicit(source, source_root_bindings=[])
        missing_result = adapt(source, missing)
        self.assertTrue(missing_result["valid"], missing_result)
        self.assertEqual((missing_result["status"], missing_result["case"]["resolution"]["reason"]["code"]), ("unsupported", "missing-source-root-binding"))

        another_root = explicit(source, source_root_bindings=[{"source_root_ref": "root", "module_id": "moved", "path_prefix": "other/src/main/java"}])
        another_root_result = adapt(source, another_root)
        self.assertTrue(another_root_result["valid"], another_root_result)
        self.assertEqual((another_root_result["status"], another_root_result["case"]["resolution"]["reason"]["code"]), ("unsupported", "source-record-outside-bound-source-root"))

        collision = explicit(source, source_root_bindings=[{"source_root_ref": "root", "module_id": "moved", "path_prefix": "edge/src/main/java/example/Wire"}])
        collision_result = adapt(source, collision)
        self.assertTrue(collision_result["valid"], collision_result)
        self.assertEqual(collision_result["case"]["resolution"]["reason"]["code"], "source-record-outside-bound-source-root")

        ambiguous = explicit(source, source_root_bindings=[
            {"source_root_ref": "root", "module_id": "moved", "path_prefix": "edge/src/main/java"},
            {"source_root_ref": "root", "module_id": "moved", "path_prefix": "."},
        ])
        ambiguous_result = adapt(source, ambiguous)
        self.assertTrue(ambiguous_result["valid"], ambiguous_result)
        self.assertEqual((ambiguous_result["status"], ambiguous_result["case"]["resolution"]["reason"]["code"]), ("unsupported", "ambiguous-source-root-binding"))

        traversal = explicit(source, source_root_bindings=[{"source_root_ref": "root", "module_id": "moved", "path_prefix": "edge/../other"}])
        traversal_result = adapt(source, traversal)
        self.assertTrue(traversal_result["valid"], traversal_result)
        self.assertEqual(traversal_result["case"]["resolution"]["reason"]["code"], "invalid-source-root-binding")

        absolute = explicit(source, source_root_bindings=[{"source_root_ref": "root", "module_id": "moved", "path_prefix": "/edge/src/main/java"}])
        absolute_result = adapt(source, absolute)
        self.assertTrue(absolute_result["valid"], absolute_result)
        self.assertEqual(absolute_result["case"]["resolution"]["reason"]["code"], "invalid-source-root-binding")

    def test_source_root_binding_allows_explicit_moved_nested_layout_and_preserves_it(self):
        source = snapshot([constructor(path="relocated/modules/edge/java/example/Wiring.java", provenance={"kind": "source", "ref": "source-1", "path": "relocated/modules/edge/java/example/Wiring.java", "line": 7})])
        input_data = explicit(source, source_root_bindings=[{"source_root_ref": "root", "module_id": "moved", "path_prefix": "relocated/modules/edge/java"}])
        result = adapt(source, input_data)
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["source_root_binding"], input_data["source_root_bindings"][0])

        collection = explicit(source, source_root_bindings=[{"source_root_ref": "root", "module_id": "moved", "path_prefix": "."}])
        collection_result = adapt(source, collection)
        self.assertTrue(collection_result["valid"], collection_result)
        self.assertEqual(collection_result["status"], "resolved")
