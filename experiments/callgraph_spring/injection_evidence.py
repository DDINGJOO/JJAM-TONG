"""Validate the draft, source/configuration-only Spring injection-evidence input.

This is deliberately a contract validator, not a Spring source extractor or a
container model.  It does not infer a bean choice from application names,
repository layout names, or incomplete input.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional


SCHEMA_VERSION = "spring-injection-evidence-input/v1-draft"
STATUSES = {"resolved", "ambiguous", "unsupported", "missing"}
SOURCE_CERTAINTY = "source_configuration"
MODULE_LAYOUT_KINDS = {"single-source-root", "nested-module"}


def _reason(code: str, detail: str) -> Dict[str, str]:
    return {"code": code, "detail": detail}


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _mapping(value: Any, label: str, reasons: List[Dict[str, str]]) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    reasons.append(_reason("invalid-container", "%s must be an object" % label))
    return {}


def _list(value: Any, label: str, reasons: List[Dict[str, str]]) -> List[Any]:
    if isinstance(value, list):
        return value
    reasons.append(_reason("invalid-container", "%s must be an array" % label))
    return []


def _string_values(value: Any, label: str, reasons: List[Dict[str, str]], reason_code: str) -> List[str]:
    values = _list(value, label, reasons)
    if not all(_nonempty_string(item) for item in values):
        reasons.append(_reason(reason_code, "%s must contain non-empty strings" % label))
    return [item for item in values if _nonempty_string(item)]


def _required_strings(data: Mapping[str, Any], fields: Iterable[str], reasons: List[Dict[str, str]], prefix: str) -> None:
    for field in fields:
        if not _nonempty_string(data.get(field)):
            reasons.append(_reason("missing-required-identifier", "%s.%s is required" % (prefix, field)))


def _request_shapes(evidence: List[Any], reasons: List[Dict[str, str]]) -> List[Dict[str, Optional[str]]]:
    requests: List[Dict[str, Optional[str]]] = []
    for index, raw in enumerate(evidence):
        prefix = "declaration_evidence[%d]" % index
        item = _mapping(raw, prefix, reasons)
        kind = item.get("kind")
        provenance = _mapping(item.get("provenance"), prefix + ".provenance", reasons)
        _required_strings(provenance, ["kind", "ref"], reasons, prefix + ".provenance")
        if provenance.get("kind") != "source":
            reasons.append(_reason("invalid-declaration-provenance", prefix + ".provenance.kind must be source"))
        if kind == "constructor_parameter" or kind == "bean_factory_parameter":
            _required_strings(item, ["consumer_ref", "requested_type"], reasons, prefix)
            requests.append({"type": item.get("requested_type"), "qualifier": item.get("qualifier")})
        elif kind == "bean_factory_method_parameters":
            if "consumer_ref" in item or "requested_type" in item:
                reasons.append(
                    _reason(
                        "invalid-factory-declaration-shape",
                        "%s must use only the nested factory_method.parameters syntax" % prefix,
                    )
                )
            method = _mapping(item.get("factory_method"), prefix + ".factory_method", reasons)
            _required_strings(method, ["ref"], reasons, prefix + ".factory_method")
            parameters = _list(method.get("parameters"), prefix + ".factory_method.parameters", reasons)
            if not parameters:
                reasons.append(_reason("invalid-factory-parameters", prefix + ".factory_method.parameters must be non-empty"))
            for parameter_index, parameter in enumerate(parameters):
                parameter_data = _mapping(
                    parameter,
                    "%s.factory_method.parameters[%d]" % (prefix, parameter_index),
                    reasons,
                )
                parameter_value = parameter_data.get("index")
                if (
                    not isinstance(parameter_value, int)
                    or isinstance(parameter_value, bool)
                    or parameter_value < 0
                ):
                    reasons.append(
                        _reason(
                            "invalid-factory-parameter-index",
                            "%s.factory_method.parameters[%d].index must be a nonnegative integer"
                            % (prefix, parameter_index),
                        )
                    )
                _required_strings(parameter_data, ["requested_type"], reasons, "%s.factory_method.parameters[%d]" % (prefix, parameter_index))
                requests.append({"type": parameter_data.get("requested_type"), "qualifier": parameter_data.get("qualifier")})
        elif kind != "proxy_or_conditional_registration":
            reasons.append(_reason("unsupported-declaration-kind", "%s.kind is not a supported declaration shape" % prefix))
    return requests


def _eligible_candidates(
    case: Mapping[str, Any], requests: List[Dict[str, Optional[str]]], active_profiles: set[str]
) -> List[List[Mapping[str, Any]]]:
    eligible_by_request: List[List[Mapping[str, Any]]] = [[] for _ in requests]
    candidates = case.get("candidate_declarations")
    for raw in candidates if isinstance(candidates, list) else []:
        candidate = raw if isinstance(raw, Mapping) else {}
        raw_profiles = candidate.get("profiles")
        candidate_profiles = set(
            profile for profile in raw_profiles if _nonempty_string(profile)
        ) if isinstance(raw_profiles, list) else set()
        for index, requested in enumerate(requests):
            if candidate.get("provided_type") != requested["type"]:
                continue
            if requested["qualifier"] is not None and candidate.get("qualifier") != requested["qualifier"]:
                continue
            if not candidate_profiles.issubset(active_profiles):
                continue
            eligible_by_request[index].append(candidate)
    return eligible_by_request


def validate_case(case: Any) -> Dict[str, Any]:
    """Return a machine-readable verdict without selecting missing/ambiguous input."""
    reasons: List[Dict[str, str]] = []
    data = _mapping(case, "case", reasons)
    _required_strings(data, ["id"], reasons, "case")
    identity = _mapping(data.get("input_identity"), "input_identity", reasons)
    build = _mapping(identity.get("build"), "input_identity.build", reasons)
    module = _mapping(identity.get("module"), "input_identity.module", reasons)
    layout = _mapping(module.get("layout"), "input_identity.module.layout", reasons)
    api_root = _mapping(identity.get("api_root"), "input_identity.api_root", reasons)
    configuration = _mapping(identity.get("configuration"), "input_identity.configuration", reasons)
    profiles = _mapping(identity.get("profiles"), "input_identity.profiles", reasons)
    _required_strings(build, ["source_revision", "artifact"], reasons, "input_identity.build")
    _required_strings(module, ["id"], reasons, "input_identity.module")
    _required_strings(layout, ["kind"], reasons, "input_identity.module.layout")
    layout_kind = layout.get("kind")
    if not isinstance(layout_kind, str) or layout_kind not in MODULE_LAYOUT_KINDS:
        reasons.append(_reason("invalid-module-layout", "module.layout.kind must be a supported layout kind"))
    elif layout_kind == "nested-module":
        if not _nonempty_string(layout.get("parent_module_ref")):
            reasons.append(_reason("invalid-module-layout", "nested-module requires parent_module_ref"))
    elif "parent_module_ref" in layout:
        reasons.append(_reason("invalid-module-layout", "single-source-root must not declare parent_module_ref"))
    roots = _list(layout.get("source_roots"), "input_identity.module.layout.source_roots", reasons)
    if not roots or not all(_nonempty_string(root) for root in roots):
        reasons.append(_reason("invalid-module-layout", "module.layout.source_roots must be non-empty strings"))
    _required_strings(api_root, ["declaration_ref", "source_root_ref"], reasons, "input_identity.api_root")
    if api_root.get("source_root_ref") not in roots:
        reasons.append(_reason("api-root-outside-module", "api_root.source_root_ref must be a declared module source root"))
    provided_refs = _list(configuration.get("provided_refs"), "input_identity.configuration.provided_refs", reasons)
    mappings = _list(configuration.get("mappings"), "input_identity.configuration.mappings", reasons)
    if not provided_refs or not all(_nonempty_string(ref) for ref in provided_refs):
        reasons.append(_reason("missing-configuration", "configuration.provided_refs must be non-empty strings"))
    if not mappings:
        reasons.append(_reason("missing-configuration-mapping", "configuration.mappings is required"))
    normalized_mappings = [
        _mapping(mapping, "input_identity.configuration.mappings[%d]" % index, reasons)
        for index, mapping in enumerate(mappings)
    ]
    for index, mapping in enumerate(normalized_mappings):
        prefix = "input_identity.configuration.mappings[%d]" % index
        _required_strings(mapping, ["configuration_ref", "source_root_ref"], reasons, prefix)
        if mapping.get("configuration_ref") not in provided_refs:
            reasons.append(
                _reason(
                    "configuration-mapping-not-provided",
                    "%s.configuration_ref must be a provided configuration reference" % prefix,
                )
            )
        if mapping.get("source_root_ref") not in roots:
            reasons.append(
                _reason(
                    "configuration-mapping-outside-module",
                    "%s.source_root_ref must be a declared module source root" % prefix,
                )
            )
    if not any(mapping.get("configuration_ref") in provided_refs and mapping.get("source_root_ref") == api_root.get("source_root_ref") for mapping in normalized_mappings):
        reasons.append(_reason("configuration-does-not-cover-api-root", "a provided configuration mapping must cover api_root.source_root_ref"))
    if not isinstance(profiles.get("provided"), bool):
        reasons.append(_reason("invalid-profiles", "profiles.provided must be boolean"))
    active_profile_values = _string_values(
        profiles.get("active"),
        "input_identity.profiles.active",
        reasons,
        "invalid-profiles",
    )

    declaration_evidence = _list(data.get("declaration_evidence"), "declaration_evidence", reasons)
    if not declaration_evidence:
        reasons.append(_reason("missing-declaration-evidence", "declaration_evidence must be non-empty"))
    requests = _request_shapes(declaration_evidence, reasons)
    for index, raw in enumerate(_list(data.get("candidate_declarations"), "candidate_declarations", reasons)):
        prefix = "candidate_declarations[%d]" % index
        candidate = _mapping(raw, prefix, reasons)
        _required_strings(candidate, ["ref", "provided_type"], reasons, prefix)
        _string_values(candidate.get("profiles"), prefix + ".profiles", reasons, "invalid-candidate-profiles")
        provenance = _mapping(candidate.get("provenance"), prefix + ".provenance", reasons)
        if provenance.get("kind") != "configuration":
            reasons.append(_reason("invalid-candidate-provenance", prefix + ".provenance.kind must be configuration"))
        if not _nonempty_string(provenance.get("ref")) or provenance.get("ref") not in provided_refs:
            reasons.append(_reason("candidate-provenance-not-provided", prefix + ".provenance.ref must be a provided configuration reference"))
    runtime_evidence = _list(data.get("runtime_evidence"), "runtime_evidence", reasons)
    resolution = _mapping(data.get("resolution"), "resolution", reasons)
    status = resolution.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        reasons.append(_reason("invalid-resolution-status", "resolution.status must be one of the contract statuses"))
    if resolution.get("certainty") != SOURCE_CERTAINTY:
        reasons.append(_reason("invalid-certainty", "this validator only accepts source_configuration declaration results"))
    if runtime_evidence:
        reasons.append(_reason("runtime-evidence-not-allowed", "source_configuration results must not claim runtime evidence"))
    selected = resolution.get("selected_declaration_ref")
    eligible_by_request = _eligible_candidates(data, requests, set(active_profile_values))
    if status == "resolved":
        if not profiles.get("provided"):
            reasons.append(_reason("profiles-not-provided", "resolved requires explicitly provided profiles"))
        unique_by_request = [candidates[0] for candidates in eligible_by_request if len(candidates) == 1]
        if len(unique_by_request) != len(requests) or not requests:
            reasons.append(_reason("resolved-without-unique-candidate", "resolved requires exactly one eligible declaration for every request"))
        elif any(candidate.get("ref") != selected for candidate in unique_by_request):
            reasons.append(_reason("selected-declaration-mismatch", "selected_declaration_ref must identify every uniquely eligible declaration"))
        if not _nonempty_string(selected):
            reasons.append(_reason("missing-selected-declaration", "resolved requires selected_declaration_ref"))
    elif isinstance(status, str) and status in {"ambiguous", "unsupported", "missing"}:
        reason_code = _mapping(resolution.get("reason"), "resolution.reason", reasons).get("code")
        if selected is not None:
            reasons.append(_reason("non-success-selected-declaration", "non-success outcomes must not select a declaration"))
        if not _nonempty_string(reason_code):
            reasons.append(_reason("missing-resolution-reason", "non-success outcomes require reason.code"))
        if status == "ambiguous" and not any(len(candidates) > 1 for candidates in eligible_by_request):
            reasons.append(_reason("ambiguous-without-multiple-candidates", "ambiguous requires multiple eligible declarations"))
        if status == "missing" and profiles.get("provided"):
            reasons.append(_reason("missing-status-with-profiles", "missing status is reserved here for omitted profiles"))
    return {"case_id": data.get("id"), "valid": not reasons, "status": status, "reasons": reasons}


def validate_contract(contract: Any) -> Dict[str, Any]:
    issues: List[Dict[str, str]] = []
    data = _mapping(contract, "contract", issues)
    if data.get("schema_version") != SCHEMA_VERSION:
        issues.append(_reason("unsupported-schema-version", "schema_version must be %s" % SCHEMA_VERSION))
    if data.get("contract_boundary") != "source-and-explicit-configuration-only":
        issues.append(_reason("invalid-contract-boundary", "contract_boundary must retain the source/configuration-only boundary"))
    cases = _list(data.get("status_cases"), "status_cases", issues)
    if not cases:
        issues.append(_reason("missing-status-cases", "status_cases must be a non-empty list"))
    results = [validate_case(case) for case in cases]
    invalid_cases = [result for result in results if not result["valid"]]
    return {"valid": not issues and not invalid_cases, "contract_reasons": issues, "cases": results}


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a draft Spring injection-evidence JSON contract.")
    parser.add_argument("input", type=Path, help="JSON contract file (not an application source tree)")
    arguments = parser.parse_args(argv)
    try:
        payload = _read_json(arguments.input)
    except (OSError, json.JSONDecodeError) as error:
        print(json.dumps({"valid": False, "contract_reasons": [_reason("invalid-json-input", str(error))]}, sort_keys=True))
        return 2
    result = validate_contract(payload)
    result["input_sha256"] = hashlib.sha256(arguments.input.read_bytes()).hexdigest()
    print(json.dumps(result, sort_keys=True))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
