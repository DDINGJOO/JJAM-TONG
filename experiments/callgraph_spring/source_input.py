"""Adapt collected Spring declarations to the explicit input contract.

The adapter joins only a source snapshot and caller-supplied configuration.  It
does not start Spring, infer a bean from a declaration, or turn source evidence
into a runtime observation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Mapping, Optional

from .injection_evidence import SOURCE_CERTAINTY, validate_case


SOURCE_SCHEMA = "jjamtong.service-source.v1"
INJECTION_SCHEMA = "jjamtong.spring-injection-declarations.v1"
SOURCE_POLICY = "source-declarations-only.v1"
PLAIN_PROFILE = re.compile(r"^[^!&|()\s]+$")


def _reason(code: str, detail: str) -> Dict[str, str]:
    return {"code": code, "detail": detail}


def _string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _relative_source_path(value: Any) -> bool:
    if not _string(value):
        return False
    path = PurePosixPath(value)
    return not path.is_absolute() and all(part not in {"", ".", ".."} for part in path.parts)


def _relative_path_prefix(value: Any) -> bool:
    """Accept a caller-declared selected-collection prefix, including "."."""
    if value == ".":
        return True
    if not _relative_source_path(value):
        return False
    return PurePosixPath(value).as_posix() == value


def _path_is_within_prefix(path: str, prefix: str) -> bool:
    """Compare normalized POSIX path components instead of textual prefixes."""
    if prefix == ".":
        return True
    path_parts = PurePosixPath(path).parts
    prefix_parts = PurePosixPath(prefix).parts
    return path_parts[:len(prefix_parts)] == prefix_parts


def _sha256(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _invalid(reasons: List[Dict[str, str]]) -> Dict[str, Any]:
    return {"valid": False, "status": "invalid", "reasons": reasons}


def _declarations(records: Iterable[Any]) -> List[Dict[str, Any]]:
    """Preserve each collected parameter, grouping factory parameters by owner."""
    output: List[Dict[str, Any]] = []
    factories: Dict[str, Dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        kind = record.get("kind")
        provenance = record.get("provenance")
        if not isinstance(provenance, Mapping):
            provenance = {}
        evidence = dict(provenance)
        if kind == "constructor_parameter":
            output.append({
                "kind": kind,
                "consumer_ref": record.get("consumerRef"),
                "requested_type": record.get("requestedType"),
                "qualifier": record.get("qualifier", {}).get("value") if isinstance(record.get("qualifier"), Mapping) else None,
                "provenance": evidence,
                "module": record.get("module"),
                "path": record.get("path"),
                "line": record.get("line"),
            })
        elif kind == "bean_factory_parameter":
            consumer = record.get("consumerRef")
            factory = factories.setdefault(str(consumer), {
                "kind": "bean_factory_method_parameters",
                "factory_method": {"ref": consumer, "parameters": []},
                "provenance": evidence,
                "module": record.get("module"),
                "path": record.get("path"),
                "line": record.get("line"),
            })
            factory["factory_method"]["parameters"].append({
                "index": record.get("parameterIndex"),
                "requested_type": record.get("requestedType"),
                "qualifier": record.get("qualifier", {}).get("value") if isinstance(record.get("qualifier"), Mapping) else None,
                "provenance": evidence,
            })
    for factory in factories.values():
        factory["factory_method"]["parameters"].sort(key=lambda item: item.get("index") if isinstance(item.get("index"), int) else -1)
        output.append(factory)
    return output


def _source_is_partial(injection: Mapping[str, Any]) -> bool:
    if injection.get("status") == "PARTIAL":
        return True
    for record in injection.get("records", []):
        if not isinstance(record, Mapping):
            return True
        qualifier = record.get("qualifier")
        if record.get("status") == "PARTIAL" or not isinstance(qualifier, Mapping) or qualifier.get("status") == "UNRESOLVED":
            return True
    return False


def _profile_reason(record: Mapping[str, Any], active_profiles: set[str]) -> Optional[str]:
    declarations = record.get("profileDeclarations")
    if not isinstance(declarations, list):
        return "unsupported-source-profile-declaration"
    for declaration in declarations:
        if not isinstance(declaration, Mapping) or declaration.get("status") != "LITERAL":
            return "unsupported-source-profile-declaration"
        values = declaration.get("values")
        if not isinstance(values, list) or len(values) != 1:
            return "unsupported-source-profile-declaration"
        profile = values[0]
        if not _string(profile) or not PLAIN_PROFILE.fullmatch(profile):
            return "unsupported-source-profile-declaration"
        if profile not in active_profiles:
            return "source-profile-not-active"
    return None


def _raw_source_reason(injection: Mapping[str, Any], records: List[Any], identity: Mapping[str, Any]) -> Optional[str]:
    """Validate only the complete source-only producer subset this adapter supports."""
    if injection.get("policy") != SOURCE_POLICY:
        return "unsupported-source-policy"
    if injection.get("status") not in ("DECLARATIONS_ONLY", "PARTIAL"):
        return "unsupported-source-status"
    module = identity.get("module") if isinstance(identity.get("module"), Mapping) else {}
    api_root = identity.get("api_root") if isinstance(identity.get("api_root"), Mapping) else {}
    expected_module = module.get("id")
    expected_api = api_root.get("declaration_ref")
    if not _string(expected_module) or not _string(expected_api):
        return "missing-source-scope"
    for record in records:
        if not isinstance(record, Mapping):
            return "malformed-source-declaration"
        if record.get("consumerRef") != expected_api:
            continue
        provenance = record.get("provenance")
        qualifier = record.get("qualifier")
        if (
            record.get("status") != "DECLARED"
            or record.get("typeEvidence") != "RESOLVED_TYPE"
            or not _relative_source_path(record.get("path"))
            or not isinstance(record.get("line"), int)
            or isinstance(record.get("line"), bool)
            or record.get("line") < 1
            or not isinstance(provenance, Mapping)
            or provenance.get("kind") != "source"
            or not _string(provenance.get("ref"))
            or provenance.get("path") != record.get("path")
            or provenance.get("line") != record.get("line")
            or not isinstance(qualifier, Mapping)
            or qualifier.get("status") not in ("ABSENT", "LITERAL")
        ):
            return "malformed-source-declaration"
        if qualifier.get("status") == "LITERAL" and not _string(qualifier.get("value")):
            return "malformed-source-declaration"
        if qualifier.get("status") == "ABSENT" and qualifier.get("value") is not None:
            return "malformed-source-declaration"
        profile_reason = _profile_reason(record, set())
        if profile_reason == "unsupported-source-profile-declaration":
            return profile_reason
    selected = [record for record in records if isinstance(record, Mapping) and record.get("consumerRef") == expected_api]
    if not selected:
        return "source-record-outside-api-root"
    if any(record.get("module") != expected_module for record in selected):
        return "source-record-outside-module"
    return None


def _source_root_binding(
    records: List[Any], identity: Mapping[str, Any], bindings: Any,
) -> tuple[Optional[Dict[str, str]], Optional[str]]:
    """Select the caller-declared root/path binding for the exact source scope.

    Producer paths are relative to the selected source collection.  This adapter
    does not derive a root from a module name or conventional project layout.
    """
    if not isinstance(bindings, list) or not bindings:
        return None, "missing-source-root-binding"
    module = identity.get("module") if isinstance(identity.get("module"), Mapping) else {}
    api_root = identity.get("api_root") if isinstance(identity.get("api_root"), Mapping) else {}
    expected_module = module.get("id")
    expected_root = api_root.get("source_root_ref")
    normalized: List[Dict[str, str]] = []
    for binding in bindings:
        if not isinstance(binding, Mapping):
            return None, "invalid-source-root-binding"
        root = binding.get("source_root_ref")
        module_id = binding.get("module_id")
        prefix = binding.get("path_prefix")
        if not _string(root) or not _string(module_id) or not _relative_path_prefix(prefix):
            return None, "invalid-source-root-binding"
        normalized.append({"source_root_ref": root, "module_id": module_id, "path_prefix": prefix})
    matching = [
        binding for binding in normalized
        if binding["source_root_ref"] == expected_root and binding["module_id"] == expected_module
    ]
    if not matching:
        return None, "missing-source-root-binding"
    if len(matching) != 1:
        return None, "ambiguous-source-root-binding"
    binding = matching[0]
    selected = [
        record for record in records
        if isinstance(record, Mapping) and record.get("consumerRef") == api_root.get("declaration_ref")
    ]
    if any(not _path_is_within_prefix(record["path"], binding["path_prefix"]) for record in selected):
        return binding, "source-record-outside-bound-source-root"
    return binding, None


def _source_profile_reason(records: Iterable[Mapping[str, Any]], active_profiles: set[str]) -> Optional[str]:
    for record in records:
        reason = _profile_reason(record, active_profiles)
        if reason:
            return reason
    return None


def _mapped_candidate(candidate: Mapping[str, Any], mappings: List[Any], api_root: Any) -> bool:
    provenance = candidate.get("provenance")
    if not isinstance(provenance, Mapping) or provenance.get("kind") != "configuration":
        return False
    return any(
        isinstance(mapping, Mapping)
        and mapping.get("configuration_ref") == provenance.get("ref")
        and mapping.get("source_root_ref") == api_root
        for mapping in mappings
    )


def _selection_input_reasons(
    identity: Mapping[str, Any], candidates: Any, candidates_supplied: bool,
) -> List[Dict[str, str]]:
    """Reject malformed explicit selection input before matching or hashing it.

    ``validate_case`` also diagnoses these shapes, but it receives the adapter's
    selected result.  This boundary must therefore validate the fields used to
    choose that result before the adapter dereferences containers or puts a
    candidate reference in a set.
    """
    reasons: List[Dict[str, str]] = []
    configuration = identity.get("configuration")
    if not isinstance(configuration, Mapping):
        return [_reason("invalid-container", "input_identity.configuration must be an object")]

    provided_refs = configuration.get("provided_refs")
    if not isinstance(provided_refs, list) or not provided_refs or not all(_string(ref) for ref in provided_refs):
        reasons.append(_reason("invalid-configuration", "input_identity.configuration.provided_refs must be non-empty strings"))
        provided_refs = []

    mappings = configuration.get("mappings")
    if not isinstance(mappings, list):
        reasons.append(_reason("invalid-container", "input_identity.configuration.mappings must be an array"))
    else:
        for index, mapping in enumerate(mappings):
            label = "input_identity.configuration.mappings[%d]" % index
            if not isinstance(mapping, Mapping):
                reasons.append(_reason("invalid-container", "%s must be an object" % label))
                continue
            configuration_ref = mapping.get("configuration_ref")
            source_root_ref = mapping.get("source_root_ref")
            if not _string(configuration_ref) or not _string(source_root_ref):
                reasons.append(_reason("invalid-configuration-mapping", "%s must contain non-empty references" % label))
            elif configuration_ref not in provided_refs:
                reasons.append(_reason("configuration-mapping-not-provided", "%s.configuration_ref must be provided" % label))

    if not candidates_supplied:
        return reasons
    if not isinstance(candidates, list):
        reasons.append(_reason("invalid-container", "candidate_declarations must be an array"))
        return reasons
    for index, candidate in enumerate(candidates):
        label = "candidate_declarations[%d]" % index
        if not isinstance(candidate, Mapping):
            reasons.append(_reason("invalid-container", "%s must be an object" % label))
            continue
        if not _string(candidate.get("ref")):
            reasons.append(_reason("missing-required-identifier", "%s.ref must be a non-empty string" % label))
        if not _string(candidate.get("provided_type")):
            reasons.append(_reason("missing-required-identifier", "%s.provided_type must be a non-empty string" % label))
        profiles = candidate.get("profiles")
        if not isinstance(profiles, list) or not all(_string(profile) for profile in profiles):
            reasons.append(_reason("invalid-candidate-profiles", "%s.profiles must be an array of non-empty strings" % label))
        provenance = candidate.get("provenance")
        if not isinstance(provenance, Mapping):
            reasons.append(_reason("invalid-container", "%s.provenance must be an object" % label))
            continue
        provenance_ref = provenance.get("ref")
        if provenance.get("kind") != "configuration":
            reasons.append(_reason("invalid-candidate-provenance", "%s.provenance.kind must be configuration" % label))
        if not _string(provenance_ref) or provenance_ref not in provided_refs:
            reasons.append(_reason("candidate-provenance-not-provided", "%s.provenance.ref must be provided" % label))
    return reasons


def adapt(source_snapshot: Any, explicit_input: Any) -> Dict[str, Any]:
    """Return one validator-ready case and its validation result.

    ``explicit_input`` must contain ``id``, ``source_snapshot_sha256``, the
    #136 ``input_identity``, and configuration ``candidate_declarations``.
    """
    reasons: List[Dict[str, str]] = []
    if not isinstance(source_snapshot, Mapping):
        return _invalid([_reason("invalid-source-snapshot", "source snapshot must be an object")])
    if not isinstance(explicit_input, Mapping):
        return _invalid([_reason("invalid-explicit-input", "explicit input must be an object")])
    if source_snapshot.get("schema") != SOURCE_SCHEMA:
        reasons.append(_reason("unsupported-source-schema", "source snapshot schema is not supported"))
    injection = source_snapshot.get("springInjection")
    if not isinstance(injection, Mapping) or injection.get("schema") != INJECTION_SCHEMA:
        reasons.append(_reason("missing-spring-injection", "a collected springInjection declaration object is required"))
    expected_snapshot = explicit_input.get("source_snapshot_sha256")
    if not _string(expected_snapshot):
        reasons.append(_reason("missing-source-snapshot-identity", "source_snapshot_sha256 is required"))
    elif expected_snapshot != _sha256(source_snapshot):
        reasons.append(_reason("source-snapshot-mismatch", "explicit source_snapshot_sha256 does not match the collected snapshot"))
    identity = explicit_input.get("input_identity")
    if not isinstance(identity, Mapping):
        reasons.append(_reason("missing-input-identity", "input_identity is required"))
        identity = {}
    service = source_snapshot.get("service")
    build = identity.get("build") if isinstance(identity, Mapping) else None
    if isinstance(service, Mapping) and isinstance(build, Mapping):
        if service.get("revision") != build.get("source_revision"):
            reasons.append(_reason("source-revision-mismatch", "source snapshot revision and explicit build revision differ"))
        if service.get("sourceSha256") != explicit_input.get("source_sha256"):
            reasons.append(_reason("source-content-mismatch", "source snapshot SHA-256 and explicit source_sha256 differ"))
    else:
        reasons.append(_reason("missing-source-build-identity", "source service and explicit build identity are required"))
    if reasons:
        return _invalid(reasons)

    selection_reasons = _selection_input_reasons(
        identity,
        explicit_input.get("candidate_declarations"),
        "candidate_declarations" in explicit_input,
    )
    if selection_reasons:
        return _invalid(selection_reasons)

    records = injection.get("records")
    binding: Optional[Dict[str, str]] = None
    raw_reason: Optional[str] = None
    binding_reason: Optional[str] = None
    if isinstance(records, list) and records and not _source_is_partial(injection):
        raw_reason = _raw_source_reason(injection, records, identity)
        if raw_reason is None:
            binding, binding_reason = _source_root_binding(
                records, identity, explicit_input.get("source_root_bindings"),
            )
    if not isinstance(records, list) or not records:
        status, reason = "missing", "missing-source-declarations"
        declarations: List[Dict[str, Any]] = []
    elif _source_is_partial(injection):
        status, reason = "unsupported", "partial-or-unresolved-source-declaration"
        declarations = _declarations(records)
    elif raw_reason:
        status, reason = "unsupported", raw_reason
        declarations = _declarations(records)
    elif binding_reason:
        status, reason = "unsupported", binding_reason
        declarations = _declarations(records)
    elif not isinstance(identity.get("profiles"), Mapping) or not identity["profiles"].get("provided"):
        status, reason = "missing", "profiles-not-provided"
        declarations = _declarations(records)
    else:
        scoped_records = [record for record in records if isinstance(record, Mapping) and record.get("consumerRef") == identity["api_root"]["declaration_ref"]]
        declarations = _declarations(scoped_records)
        active_values = identity["profiles"].get("active")
        if not isinstance(active_values, list) or not all(_string(value) for value in active_values):
            status, reason = "unsupported", "invalid-active-profiles"
        elif (profile_reason := _source_profile_reason(scoped_records, set(active_values))):
            status, reason = "unsupported", profile_reason
        else:
            candidates = explicit_input.get("candidate_declarations")
            if not isinstance(candidates, list):
                status, reason = "missing", "missing-candidate-declarations"
            else:
                requested = []
                for declaration in declarations:
                    if declaration["kind"] == "bean_factory_method_parameters":
                        requested.extend(declaration["factory_method"]["parameters"])
                    else:
                        requested.append(declaration)
                active = set(active_values)
                mappings = identity.get("configuration", {}).get("mappings", [])
                api_root = identity["api_root"].get("source_root_ref")
                matches = []
                for request in requested:
                    matches.append([candidate for candidate in candidates if isinstance(candidate, Mapping)
                                    and candidate.get("provided_type") == request.get("requested_type")
                                    and (request.get("qualifier") is None or candidate.get("qualifier") == request.get("qualifier"))
                                    and isinstance(candidate.get("profiles"), list)
                                    and all(_string(profile) for profile in candidate["profiles"])
                                    and set(candidate["profiles"]).issubset(active)
                                    and _mapped_candidate(candidate, mappings, api_root)])
                candidate_matches_without_mapping = any(
                    isinstance(candidate, Mapping)
                    and candidate.get("provided_type") == request.get("requested_type")
                    and (request.get("qualifier") is None or candidate.get("qualifier") == request.get("qualifier"))
                    and isinstance(candidate.get("profiles"), list)
                    and all(_string(profile) for profile in candidate["profiles"])
                    and set(candidate["profiles"]).issubset(active)
                    and not _mapped_candidate(candidate, mappings, api_root)
                    for request in requested for candidate in candidates
                )
                if any(len(items) > 1 for items in matches):
                    status, reason = "ambiguous", "multiple-eligible-declarations"
                elif not matches or any(len(items) == 0 for items in matches):
                    status, reason = ("unsupported", "candidate-configuration-does-not-cover-api-root") if candidate_matches_without_mapping else ("unsupported", "no-eligible-configuration-declaration")
                elif len({items[0].get("ref") for items in matches}) != 1:
                    status, reason = "unsupported", "multiple-request-selection-not-representable"
                else:
                    status, reason = "resolved", ""

    case: Dict[str, Any] = {
        "id": explicit_input.get("id"), "input_identity": identity,
        "declaration_evidence": declarations,
        "candidate_declarations": explicit_input.get("candidate_declarations", []),
        "runtime_evidence": [],
        "resolution": {"status": status, "certainty": SOURCE_CERTAINTY},
    }
    if status == "resolved":
        case["resolution"]["selected_declaration_ref"] = next(iter({item[0].get("ref") for item in matches}))
    else:
        case["resolution"]["reason"] = {"code": reason}
    verdict = validate_case(case)
    if not verdict["valid"]:
        return _invalid(verdict["reasons"])
    result: Dict[str, Any] = {"valid": verdict["valid"], "status": status, "case": case, "validation": verdict}
    if binding is not None:
        result["source_root_binding"] = binding
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Adapt collected Spring declarations to explicit source/configuration input.")
    parser.add_argument("source_snapshot", type=Path)
    parser.add_argument("explicit_input", type=Path)
    arguments = parser.parse_args(argv)
    try:
        result = adapt(json.loads(arguments.source_snapshot.read_text(encoding="utf-8")), json.loads(arguments.explicit_input.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as error:
        result = _invalid([_reason("invalid-json-input", str(error))])
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
