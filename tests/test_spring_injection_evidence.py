import copy
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from experiments.callgraph_spring.injection_evidence import validate_contract


ROOT = Path(__file__).resolve().parents[1]
CONTRACT_DOCUMENT = ROOT / "docs/experiments/SPRING-INJECTION-EVIDENCE-CONTRACT.md"


def contract_payload():
    text = CONTRACT_DOCUMENT.read_text(encoding="utf-8")
    match = re.search(r"## 기계 확인 가능한 합성 사례.*?```json\n(.*?)\n```", text, re.S)
    if not match:
        raise AssertionError("contract JSON block not found")
    return json.loads(match.group(1))


class InjectionEvidenceValidationTest(unittest.TestCase):
    def test_all_seven_documented_cases_are_valid(self):
        result = validate_contract(contract_payload())
        self.assertTrue(result["valid"], result)
        self.assertEqual(7, len(result["cases"]))

    def test_six_invalid_variants_remain_non_successful(self):
        base = contract_payload()
        variants = []

        missing_build = copy.deepcopy(base)
        missing_build["status_cases"][0]["input_identity"]["build"].pop("artifact")
        variants.append(missing_build)

        no_profile_but_resolved = copy.deepcopy(base)
        target = no_profile_but_resolved["status_cases"][0]
        target["input_identity"]["profiles"]["provided"] = False
        variants.append(no_profile_but_resolved)

        multiple_selected = copy.deepcopy(base)
        target = multiple_selected["status_cases"][5]
        target["resolution"] = {"status": "resolved", "certainty": "source_configuration", "selected_declaration_ref": "decl:zeta-one"}
        variants.append(multiple_selected)

        bad_factory_shape = copy.deepcopy(base)
        bad_factory_shape["status_cases"][3]["declaration_evidence"][0]["factory_method"]["parameters"] = []
        variants.append(bad_factory_shape)

        unmapped_moved_module = copy.deepcopy(base)
        unmapped_moved_module["status_cases"][2]["input_identity"]["configuration"]["mappings"][0]["source_root_ref"] = "src-root:edge"
        variants.append(unmapped_moved_module)

        selected_missing = copy.deepcopy(base)
        selected_missing["status_cases"][4]["resolution"]["selected_declaration_ref"] = "decl:invented"
        variants.append(selected_missing)

        missing_second_factory_parameter = copy.deepcopy(base)
        missing_second_factory_parameter["status_cases"][3]["declaration_evidence"][0]["factory_method"]["parameters"].append(
            {"index": 1, "requested_type": "contract:Absent", "qualifier": "none"}
        )
        variants.append(missing_second_factory_parameter)

        runtime_candidate_provenance = copy.deepcopy(base)
        runtime_candidate_provenance["status_cases"][0]["candidate_declarations"][0]["provenance"] = {"kind": "runtime", "ref": "trace:synthetic"}
        variants.append(runtime_candidate_provenance)

        self.assertEqual(8, len(variants))
        for variant in variants:
            with self.subTest(variant=len(variants)):
                self.assertFalse(validate_contract(variant)["valid"])

    def test_malformed_contract_containers_remain_structured_non_successes(self):
        base = contract_payload()
        variants = []
        for path, replacement in [
            (("status_cases", 0, "runtime_evidence"), {}),
            (("status_cases", 0, "candidate_declarations"), {}),
            (("status_cases", 0, "input_identity", "profiles", "active"), {}),
            (("status_cases", 0, "input_identity", "profiles", "active"), [{}]),
            (("status_cases", 0, "candidate_declarations", 0, "profiles"), [{}]),
            (("status_cases", 0, "resolution", "status"), []),
            (("status_cases", 0, "declaration_evidence", 0, "provenance"), []),
        ]:
            variant = copy.deepcopy(base)
            target = variant
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = replacement
            variants.append(variant)

        for variant in variants:
            with self.subTest(variant=variant):
                result = validate_contract(variant)
                self.assertFalse(result["valid"])
                reasons = [reason["code"] for case in result["cases"] for reason in case["reasons"]]
                self.assertTrue(
                    {
                        "invalid-container",
                        "invalid-profiles",
                        "invalid-candidate-profiles",
                        "invalid-resolution-status",
                    }.intersection(reasons),
                    reasons,
                )

    def test_contract_boundaries_reject_malformed_layouts_mappings_and_factory_shapes(self):
        base = contract_payload()
        variants = []

        for replacement in ["0", -1, True]:
            invalid_index = copy.deepcopy(base)
            invalid_index["status_cases"][3]["declaration_evidence"][0]["factory_method"]["parameters"][0]["index"] = replacement
            variants.append((invalid_index, "invalid-factory-parameter-index"))

        unsupported_layout = copy.deepcopy(base)
        unsupported_layout["status_cases"][0]["input_identity"]["module"]["layout"]["kind"] = "arbitrary-layout"
        variants.append((unsupported_layout, "invalid-module-layout"))

        nested_without_parent = copy.deepcopy(base)
        nested_without_parent["status_cases"][2]["input_identity"]["module"]["layout"].pop("parent_module_ref")
        variants.append((nested_without_parent, "invalid-module-layout"))

        single_with_parent = copy.deepcopy(base)
        single_with_parent["status_cases"][0]["input_identity"]["module"]["layout"]["parent_module_ref"] = "module:unexpected"
        variants.append((single_with_parent, "invalid-module-layout"))

        mapping_with_unknown_configuration = copy.deepcopy(base)
        mapping_with_unknown_configuration["status_cases"][0]["input_identity"]["configuration"]["mappings"][0]["configuration_ref"] = "cfg:unknown"
        variants.append((mapping_with_unknown_configuration, "configuration-mapping-not-provided"))

        mapping_outside_module = copy.deepcopy(base)
        mapping_outside_module["status_cases"][0]["input_identity"]["configuration"]["mappings"][0]["source_root_ref"] = "src-root:outside"
        variants.append((mapping_outside_module, "configuration-mapping-outside-module"))

        flat_and_nested_factory = copy.deepcopy(base)
        flat_and_nested_factory["status_cases"][3]["declaration_evidence"][0]["requested_type"] = "contract:Port"
        variants.append((flat_and_nested_factory, "invalid-factory-declaration-shape"))

        for malformed_kind in [[], {}]:
            malformed_declaration_kind = copy.deepcopy(base)
            malformed_declaration_kind["status_cases"][0]["declaration_evidence"][0]["kind"] = malformed_kind
            variants.append((malformed_declaration_kind, "unsupported-declaration-kind"))

        for variant, reason_code in variants:
            with self.subTest(reason_code=reason_code):
                result = validate_contract(variant)
                self.assertFalse(result["valid"], result)
                reasons = [reason["code"] for case in result["cases"] for reason in case["reasons"]]
                self.assertIn(reason_code, reasons)

    def test_cli_reports_contract_boundary_reason_without_traceback(self):
        invalid = contract_payload()
        invalid["status_cases"][3]["declaration_evidence"][0]["factory_method"]["parameters"][0]["index"] = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(invalid), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, "-m", "experiments.callgraph_spring.injection_evidence", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(1, completed.returncode, completed.stderr)
        self.assertEqual("", completed.stderr)
        output = json.loads(completed.stdout)
        self.assertFalse(output["valid"])
        self.assertIn(
            "invalid-factory-parameter-index",
            [reason["code"] for case in output["cases"] for reason in case["reasons"]],
        )

    def test_cli_returns_json_and_nonzero_for_invalid_input(self):
        valid = contract_payload()
        invalid = copy.deepcopy(valid)
        invalid["status_cases"][0]["resolution"]["selected_declaration_ref"] = "decl:not-a-candidate"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(invalid), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, "-m", "experiments.callgraph_spring.injection_evidence", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(1, completed.returncode, completed.stderr)
        output = json.loads(completed.stdout)
        self.assertFalse(output["valid"])
        self.assertTrue(output["input_sha256"])

    def test_cli_reports_malformed_container_without_a_traceback(self):
        invalid = contract_payload()
        invalid["status_cases"][0]["input_identity"]["profiles"]["active"] = [{}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(invalid), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, "-m", "experiments.callgraph_spring.injection_evidence", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(1, completed.returncode, completed.stderr)
        output = json.loads(completed.stdout)
        self.assertFalse(output["valid"])
        self.assertIn(
            "invalid-profiles",
            [reason["code"] for case in output["cases"] for reason in case["reasons"]],
        )


if __name__ == "__main__":
    unittest.main()
