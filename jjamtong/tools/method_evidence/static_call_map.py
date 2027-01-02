"""Show direct JavaParser calls from one approved method index on stdin."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from functools import partial
import json
import re
import sys
from unicodedata import category

from .call_target_delta import (
    _PACKAGE_PART_CATEGORIES,
    _PACKAGE_START_CATEGORIES,
    _WALA_ENTRYPOINT_POLICIES,
    _WALA_EXPLICIT_ROOT,
    _WALA_JAVA_MODES,
    _boot_dependencies,
    _endpoint,
    _includes_class,
    _java_runtime_settings,
    _known_text_setting,
    _package_exclusion,
)
from .declaration_lookup import (
    _METHOD_INDEX_SCHEMA,
    _UnsupportedSourceFormat,
    _require_source_fields,
    _source_display_paths,
    _source_display_records,
    _source_provenance,
    _usable_source_path,
    _valid_index_key,
    _validate_source_approval,
    _validate_source_index,
    _validate_source_provenance,
    _verified_source_paths,
    lookup_declaration_from_source,
)
from .evidence import (
    BUILD_FIELDS, HEX64, MAX_BYTES, _SOURCE_PATH_POLICY, _record_key, _valid_source_module, digest,
)


METHOD_FIELDS = ("module", "class", "name", "descriptor")
APPROVAL_FIELDS = {"buildIdentity", "analysisRunId", "indexSha256"}
_DISPLAY_PATHS_FIELD = "displaySourcePaths"
_DISPLAY_APPROVAL_FIELD = "sourceDisplay"
CALL_KINDS = {"declared-call", "declared-constructor-call"}
CALL_LIMIT = 20
OBSERVATION = "NOT_COLLECTED"
_CALLER_LOCATION_AMBIGUOUS = "CALLER_LOCATION_AMBIGUOUS"
# JavaParserAnalysis publishes distinct identity fields for each reason.
_UNRESOLVED_CALL_REASONS = {
    "call-resolution-failed", "constructor-resolution-failed", "reflection-target-not-inferred",
    "lambda-body-not-attributed-to-enclosing-method", "method-reference-not-expanded",
}
_BODYLESS_REASONS = {"native-body-unavailable", "no-body-declaration"}
_PACKAGE_REASONS = {"excluded-package", "outside-include-package"}
_EXCLUDED_CALL_REASONS = {reason + "-call" for reason in _PACKAGE_REASONS} | {"non-application-call"}
_DIAGNOSTIC_IDENTITIES = {"caller", "method", "target"}
_UNRECORDED_VERSIONS = {"unknown", "unspecified", "unavailable", "n/a", "none", "null"}
_SUPPORTED_LANGUAGE_LEVELS = frozenset(level for _, _, level in _WALA_JAVA_MODES.values())
_OFFLINE_DEPENDENCY_MODE = "offline-supplied-runtime-jars"
_OFFLINE_ADAPTER_VERSION = "0.2.4-offline.2"

_DESCRIPTOR_CLASS = re.compile(r"L([^;]+);")


class _Refusal(Exception):
    def __init__(self, status, reason):
        self.outcome = {"status": status, "reason": reason, "observation": OBSERVATION}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default errors can echo paths and unapproved identifiers.
        raise _Refusal("UNSUPPORTED", "INVALID_ARGUMENTS")


def _unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return fields


def _invalid_constant(_):
    raise ValueError("Non-JSON constant")


def _decode(payload, reason):
    try:
        return json.loads(payload, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (RecursionError, ValueError):
        raise _Refusal("UNSUPPORTED", reason) from None


def _parse_approval(argument):
    if argument is None:
        raise _Refusal("UNKNOWN", "INDEX_APPROVAL_NOT_PROVIDED")
    record = _decode(argument, "INVALID_INDEX_APPROVAL")
    if not isinstance(record, dict) or record.keys() - (
        APPROVAL_FIELDS | {_DISPLAY_PATHS_FIELD, _DISPLAY_APPROVAL_FIELD}
    ):
        raise _Refusal("UNSUPPORTED", "INVALID_INDEX_APPROVAL")
    build = record.get("buildIdentity")
    if (any(record.get(field) is None for field in APPROVAL_FIELDS)
            or isinstance(build, dict) and any(build.get(field) is None for field in BUILD_FIELDS)):
        raise _Refusal("UNKNOWN", "INDEX_APPROVAL_NOT_PROVIDED")
    try:
        identity = _validate_source_approval(build, record["analysisRunId"], record["indexSha256"])
    except ValueError:
        raise _Refusal("UNSUPPORTED", "INVALID_INDEX_APPROVAL") from None
    if _DISPLAY_PATHS_FIELD in record and not isinstance(record[_DISPLAY_PATHS_FIELD], list):
        raise _Refusal("UNSUPPORTED", "INVALID_INDEX_APPROVAL")
    if _DISPLAY_APPROVAL_FIELD in record and not isinstance(record[_DISPLAY_APPROVAL_FIELD], dict):
        raise _Refusal("UNSUPPORTED", "INVALID_INDEX_APPROVAL")
    return {"approved_build_identity": identity, "approved_analysis_run_id": record["analysisRunId"],
            "approved_index_sha256": record["indexSha256"], "approved_source_paths": record.get(_DISPLAY_PATHS_FIELD),
            "approved_source_display": record.get(_DISPLAY_APPROVAL_FIELD)}


def _read_index(stream):
    try:
        # One overflow byte distinguishes an exactly full stream from a prefix.
        payload = stream.read(MAX_BYTES + 1)
    except (OSError, ValueError):
        raise _Refusal("UNKNOWN", "INDEX_UNREADABLE") from None
    if not payload:
        raise _Refusal("UNKNOWN", "INDEX_NOT_PROVIDED")
    if len(payload) > MAX_BYTES:
        raise _Refusal("UNSUPPORTED", "INDEX_BYTE_LIMIT")
    try:
        payload = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise _Refusal("UNSUPPORTED", "INVALID_INDEX_JSON") from None
    return _decode(payload, "INVALID_INDEX_JSON")


def _java_identifier(value):
    # JavaParser symbols come from Java source, a narrower grammar than JVM names.
    return (bool(value) and category(value[0]) in _PACKAGE_START_CATEGORIES
            and all(category(character) in _PACKAGE_PART_CATEGORIES for character in value[1:]))


def _method_key(record):
    key = _record_key(record)
    if key is None or not _valid_index_key(key) or _endpoint(record) != key:
        return None
    module, owner, name, descriptor = key
    if (_valid_source_module(module) and all(map(_java_identifier, owner.split(".")))
            and (name == "<init>" or _java_identifier(name))
            and all(_java_identifier(part) for class_name in _DESCRIPTOR_CLASS.findall(descriptor)
                    for part in class_name.split("/"))):
        return key
    return None


def _has_body(declaration):
    return (declaration.get("hasBody") is True
            and declaration.get("abstract") is False and declaration.get("native") is False)


def _declaration_lines(owners):
    lines = defaultdict(lambda: defaultdict(set))
    for key, declaration in owners.items():
        source, line = declaration.get("source"), declaration.get("line")
        if not isinstance(source, str) or type(line) is not int or line <= 0:
            continue
        binary_owner = key[1]
        lines[source, binary_owner][line].add(key)
        # The producer joins nested class names with '$'. Names containing it
        # cannot prove a declaration is top-level, even when '$' is literal.
        if "$" not in binary_owner.rsplit(".", 1)[-1]:
            lines[source, None][line].add(key)
    return {group: (sorted(by_line), by_line) for group, by_line in lines.items()}


def _source_file(record, *, source_paths, allow_groups):
    if "sourceGroup" in record:
        group = record["sourceGroup"]
        if allow_groups and type(group) is int and group > 0 and not {"source", "line", "column"} & record.keys():
            return group
        return None
    source = record.get("source")
    return source if _usable_source_path(source, source_paths) else None


def _known_other_call_file(record, owner, selected, source_file):
    call_file, owner_file, selected_file = map(source_file, (record, owner, selected))
    return call_file is not None and call_file == owner_file and selected_file is not None and call_file != selected_file


def _call_site_issue(record, declaration, source_file, declaration_lines):
    source, caller_source = source_file(record), source_file(declaration)
    if source is not None and caller_source is not None and source != caller_source:
        return "CALL_SITE_SOURCE_MISMATCH"
    line, caller_line = record.get("line"), declaration.get("line")
    if (not isinstance(source, str) or caller_source is None
            or any(type(value) is not int or value <= 0 for value in (line, caller_line))):
        return "CALL_SITE_LOCATION_UNAVAILABLE"
    if line < caller_line:
        return "CALL_SITE_BEFORE_DECLARATION"
    # Top-level callables and members of the same binary owner cannot nest
    # inside this callable. Declaration start lines cannot order a shared line.
    issue = None
    caller_key = _record_key(declaration)
    for owner in (declaration["class"], None):
        starts, by_line = declaration_lines.get((source, owner), ((), {}))
        peers = by_line.get(caller_line)
        if peers and peers != {caller_key}:
            issue = _CALLER_LOCATION_AMBIGUOUS
        later = bisect_right(starts, caller_line)
        if later == len(starts):
            continue
        if line > starts[later]:
            return "CALL_SITE_AFTER_LATER_DECLARATION"
        if line == starts[later]:
            issue = _CALLER_LOCATION_AMBIGUOUS
    return issue


def _project_declaration(declaration):
    status = declaration["status"]
    if status == "MATCHED":
        return {field: declaration[field] for field in ("status", "source", "line", "pathBasis", "lineKind")}
    reason = declaration["reason"]
    if reason == "INVALID_DECLARATION_LOCATION":
        status = "PARTIAL"
    return {"status": status, "reason": reason}


def _diagnostic_reasons(parser, entry, inventory, known_owners, packages, source_file, declaration_lines):
    reasons = set()
    selected = known_owners.get(entry, {})
    for field, reason in (("unresolved", "UNRESOLVED_CALL_OR_DECLARATION"), ("excluded", "EXCLUDED_CALL")):
        if field not in parser:
            reasons.add("CALL_DIAGNOSTICS_UNAVAILABLE")
            continue
        for record in parser[field]:
            if not isinstance(record, dict) or not isinstance(record.get("reason"), str) or not record["reason"]:
                reasons.add("CALL_DIAGNOSTICS_UNAVAILABLE")
                continue
            identities = {key: _method_key(record[key]) for key in record.keys() & _DIAGNOSTIC_IDENTITIES}
            if None in identities.values():
                reasons.add("DIAGNOSTIC_OWNER_INVALID")
                continue
            if any(key[0] != entry[0] for key in identities.values()):
                reasons.add("DIAGNOSTIC_OWNER_MODULE_MISMATCH")
                continue
            discriminator = record["reason"]
            if field == "unresolved" and discriminator == "declaration-resolution-failed":
                reasons.add("DIAGNOSTIC_OWNER_INVALID" if identities else reason)
            elif field == "unresolved" and discriminator in _BODYLESS_REASONS:
                owner = identities.get("method")
                method = known_owners.get(owner, {})
                if (record.keys() != {"method", "reason"} or method.get("hasBody") is not False
                        or method.get("abstract") is not False
                        or method.get("native") is not (discriminator == "native-body-unavailable")):
                    reasons.add("DIAGNOSTIC_OWNER_UNVERIFIED")
                elif owner == entry:
                    reasons.add(reason)
            elif field == "excluded" and discriminator in _PACKAGE_REASONS:
                owner = identities.get("method")
                if (record.keys() != {"method", "reason"} or owner is None or owner in inventory
                        or _package_exclusion(owner[1], *packages) != discriminator):
                    reasons.add("DIAGNOSTIC_OWNER_UNVERIFIED")
            elif (field == "unresolved" and discriminator in _UNRESOLVED_CALL_REASONS
                  or field == "excluded" and discriminator in _EXCLUDED_CALL_REASONS):
                issue = _diagnostic_call_issue(identities, discriminator, record, known_owners, packages,
                                               source_file, declaration_lines)
                caller = identities.get("caller")
                if (issue == "CALL_SITE_LOCATION_UNAVAILABLE" and caller != entry
                        and _known_other_call_file(record, known_owners[caller], selected, source_file)):
                    continue
                if issue is not None and issue != _CALLER_LOCATION_AMBIGUOUS:
                    reasons.add(issue)
                if caller == entry:
                    if issue in {None, "CALL_SITE_LOCATION_UNAVAILABLE"}:
                        reasons.add(reason)
                    elif issue == _CALLER_LOCATION_AMBIGUOUS:
                        reasons.add("DIAGNOSTIC_OWNER_UNVERIFIED")
                elif (issue in {None, _CALLER_LOCATION_AMBIGUOUS} and _has_body(selected)
                      and _call_site_issue(record, selected, source_file, declaration_lines)
                      in {None, _CALLER_LOCATION_AMBIGUOUS}):
                    reasons.add("DIAGNOSTIC_OWNER_UNVERIFIED")
            else:
                reasons.add("CALL_DIAGNOSTICS_UNAVAILABLE")
    return reasons


def _diagnostic_call_issue(identities, discriminator, record, known_owners, packages, source_file, declaration_lines):
    excluded = discriminator in _EXCLUDED_CALL_REASONS
    if identities.keys() != ({"caller", "target"} if excluded else {"caller"}):
        return "DIAGNOSTIC_OWNER_INVALID"
    declaration = known_owners.get(identities["caller"])
    if declaration is None or not _has_body(declaration):
        return "DIAGNOSTIC_OWNER_UNVERIFIED"
    if excluded:
        scope_reason = _package_exclusion(identities["target"][1], *packages)
        if discriminator != (scope_reason + "-call" if scope_reason else "non-application-call"):
            return "DIAGNOSTIC_OWNER_UNVERIFIED"
    return _call_site_issue(record, declaration, source_file, declaration_lines)


def _direct_calls(index, parser, entry, lookup, declaration, source_file, display_paths):
    scope = index["config"]["scope"]
    packages = scope["includePackage"], scope["excludedPackages"]
    parser_methods = Counter(map(_record_key, parser["methods"]))
    combined_methods = Counter(map(_record_key, index["methods"]))
    known_owners = {
        key: row for row in parser["methods"]
        if (key := _record_key(row)) is not None and parser_methods[key] == combined_methods[key] == 1
        and key[0] == entry[0] and _includes_class(key[1], *packages)
    }
    wala = index["staticEvidence"].get("wala")
    wala_methods = wala.get("methods") if isinstance(wala, dict) else None
    inventory = parser_methods.keys() | combined_methods.keys()
    declaration_lines = _declaration_lines(known_owners)
    selected = known_owners.get(entry, {})
    reasons = _diagnostic_reasons(parser, entry, inventory, known_owners, packages, source_file, declaration_lines)
    # create_index publishes one combined entry for each method in either analyzer.
    wala_keys = set(map(_record_key, wala_methods)) if isinstance(wala_methods, list) else set()
    union = parser_methods.keys() | wala_keys
    if (not wala_keys or any(key is None or key[0] != entry[0] for key in union)
            or combined_methods.keys() != union or any(count != 1 for count in combined_methods.values())
            or parser_methods[entry] != 1):
        reasons.add("INCONSISTENT_METHOD_INVENTORY")
    targets = {entry: declaration}
    calls = []
    seen_rows = set()
    for record in parser["calls"]:
        caller = _method_key(record.get("caller")) if isinstance(record, dict) else None
        if caller not in known_owners:
            reasons.add("CALLER_IDENTITY_UNAVAILABLE")
            continue
        owner = known_owners[caller]
        if not _has_body(owner):
            reasons.add("CALLER_BODY_UNAVAILABLE")
            continue
        issue = _call_site_issue(record, owner, source_file, declaration_lines)
        if (issue == "CALL_SITE_LOCATION_UNAVAILABLE" and caller != entry
                and _known_other_call_file(record, owner, selected, source_file)):
            continue
        if issue is not None and issue != _CALLER_LOCATION_AMBIGUOUS:
            reasons.add(issue)
            if issue != "CALL_SITE_LOCATION_UNAVAILABLE":
                continue
        if caller != entry:
            if (issue in {None, _CALLER_LOCATION_AMBIGUOUS} and _has_body(selected)
                    and _call_site_issue(record, selected, source_file, declaration_lines)
                    in {None, _CALLER_LOCATION_AMBIGUOUS}):
                reasons.add(_CALLER_LOCATION_AMBIGUOUS)
            continue
        if issue == _CALLER_LOCATION_AMBIGUOUS:
            reasons.add(issue)
        kind = record.get("kind")
        target = _method_key(record.get("target"))
        if target is None or target[0] != entry[0] or not _includes_class(target[1], *packages):
            reasons.add("TARGET_IDENTITY_UNAVAILABLE_OR_OUTSIDE_SCOPE")
            continue
        if (not isinstance(kind, str) or kind not in CALL_KINDS
                or (target[2] == "<init>") != (kind == "declared-constructor-call")):
            reasons.add("UNSUPPORTED_CALL_KIND")
            continue
        # The map reports one row per target, kind, file and line. Screened
        # publications can preserve equality through their index-local groups.
        has_location = issue in {None, _CALLER_LOCATION_AMBIGUOUS}
        row_key = None
        if has_location:
            row_key = (target, kind, record["source"], record["line"])
        else:
            file_group, line_group = source_file(record), record.get("callLineGroup")
            if (type(file_group) is int and file_group == source_file(owner)
                    and type(line_group) is int and line_group > 0):
                row_key = (target, kind, file_group, line_group)
        if row_key in seen_rows:
            continue
        if len(calls) == CALL_LIMIT:
            reasons.add("CALL_LIMIT_REACHED")
            continue
        if row_key is not None:
            seen_rows.add(row_key)
        if target not in targets:
            targets[target] = _project_declaration(
                lookup_declaration_from_source(index, target, **lookup)
            )
        location = targets[target]
        if location["status"] != "MATCHED":
            reasons.add("TARGET_DECLARATION_UNAVAILABLE")
        # A shared declaration boundary leaves attribution uncertain even
        # when the approved publication supplies a usable path and line.
        if has_location and display_paths is not None and record["source"] in display_paths:
            site = {"status": "MATCHED", "source": record["source"], "line": record["line"],
                    "pathBasis": "source-root", "lineKind": "call-site"}
        else:
            reasons.add("CALL_SITE_LOCATION_UNAVAILABLE")
            site = {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"}
        calls.append({"target": dict(zip(METHOD_FIELDS, target)), "kind": kind,
                      "callSite": site, "declaration": location})
    return calls, reasons


def _valid_offline_provenance(index):
    reason = "INVALID_INDEX_PROVENANCE"
    runtime, inputs, config = index["provenance"], index["input"], index["config"]
    _require_source_fields(runtime, reason, offlineApproval=dict, offlineConfig=dict)
    _require_source_fields(inputs, reason, configSha256=str)
    approval, offline_config = runtime["offlineApproval"], runtime["offlineConfig"]
    fingerprints = ("manifestSha256", "launcherSha256", "analyzerSha256")
    _require_source_fields(approval, reason, release=str, **dict.fromkeys(fingerprints, str))
    _require_source_fields(offline_config, reason, artifactFormat=str, entrypointPolicy=str,
                           scope=dict, module=str, entrypoint=str)
    module, entrypoint = offline_config["module"], offline_config["entrypoint"]
    # The launcher records the supplied entrypoint. WALA uses its binary name.
    main = {"module": module, "class": entrypoint.replace("/", "."), "name": "main",
            "descriptor": "([Ljava/lang/String;)V"}
    return (bool(approval["release"].strip())
            and all(HEX64.fullmatch(approval[field]) for field in fingerprints)
            and offline_config["artifactFormat"] == "plain" and offline_config["entrypointPolicy"] == "main"
            and module == index["buildIdentity"]["module"] and offline_config["scope"] == config["scope"]
            and _method_key(main) is not None and config["tools"]["wala"]["entrypoints"] == [main]
            and inputs["configSha256"] == digest(offline_config))


def _valid_runtime_provenance(index, parser):
    runtime, inputs = index["provenance"], index["input"]
    dependency_mode = _known_text_setting(runtime.get("dependencyMode"))
    offline = dependency_mode == _OFFLINE_DEPENDENCY_MODE
    if offline != (runtime["adapterVersion"] == _OFFLINE_ADAPTER_VERSION):
        return False
    if not offline and ("offlineApproval" in runtime or "offlineConfig" in runtime):
        return False
    mode = _WALA_EXPLICIT_ROOT if offline else _WALA_ENTRYPOINT_POLICIES.get(dependency_mode)
    if mode is None or any(len(runtime[field]) > 4096 for field in ("javaVersion", "javaVendor")):
        return False
    # The Java producer selects all three settings from the same input mode.
    features, bytecode_cap, language_level = _WALA_JAVA_MODES[mode]
    java = _java_runtime_settings(runtime)
    release = runtime.get("maximumBytecodeRelease")
    if (not java["javaVersion"] or not java["javaVendor"]
            or re.split(r"[.+-]", java["javaVersion"], maxsplit=1)[0] not in features
            or release != bytecode_cap):
        return False

    if isinstance(parser, dict) and parser.get("languageLevel") != language_level:
        return False

    class_input, metadata_input = inputs["classInputSha256"], inputs["metadataInputSha256"]
    if not HEX64.fullmatch(class_input) or not HEX64.fullmatch(metadata_input):
        return False
    if mode == _WALA_EXPLICIT_ROOT:
        return (class_input == inputs["artifactSha256"] and "dependencyArtifacts" not in inputs
                and (not offline or _valid_offline_provenance(index)))
    dependencies = inputs.get("dependencyArtifacts")
    _, _, complete = _boot_dependencies(dependencies)
    return class_input != inputs["artifactSha256"] and (dependencies == [] or complete)


def _validate_call_provenance(index):
    reason = "INVALID_INDEX_PROVENANCE"
    _validate_source_provenance(index, require_exclusions=True)
    _require_source_fields(index, reason, limitations=list, identityAssurance=str)
    if any(not isinstance(item, str) for item in index["limitations"]):
        raise _UnsupportedSourceFormat(reason)
    _require_source_fields(index["provenance"], reason, javaVersion=str, javaVendor=str,
                           dependencyMode=str, maximumBytecodeRelease=int)
    inputs = index["input"]
    _require_source_fields(inputs, reason, classInputSha256=str, metadataInputSha256=str)
    if "dependencyArtifacts" in inputs:
        _require_source_fields(inputs, reason, dependencyArtifacts=list)
        for artifact in inputs["dependencyArtifacts"]:
            if not isinstance(artifact, dict):
                raise _UnsupportedSourceFormat(reason)
            _require_source_fields(artifact, reason, entry=str, sha256=str)
    tools = index.get("staticEvidence")
    parser = tools.get("javaparser") if isinstance(tools, dict) else None
    if isinstance(parser, dict):
        if "languageLevel" in parser:
            level_reason = "UNSUPPORTED_JAVAPARSER_LANGUAGE_LEVEL"
            _require_source_fields(parser, level_reason, languageLevel=str)
            if parser["languageLevel"] not in _SUPPORTED_LANGUAGE_LEVELS:
                raise _UnsupportedSourceFormat(level_reason)
        if "methods" in parser:
            _require_source_fields(parser, "EXPECTED_DECLARATION_LIST", methods=list)
    if isinstance(tools, dict) and tools.get("wala") is not None:
        _require_source_fields(tools, reason, wala=dict)
        if "methods" in tools["wala"]:
            _require_source_fields(tools["wala"], reason, methods=list)
    config = index["config"]
    versions = (config["adapter"], config["tools"]["javaparser"]["version"], config["tools"]["wala"]["version"])
    if (any(version.strip().casefold() in _UNRECORDED_VERSIONS for version in versions)
            or not _valid_runtime_provenance(index, parser)):
        raise ValueError("Invalid analyzer runtime or version")


def _check_index_provenance(index):
    if isinstance(index, dict) and "schema" not in index:
        raise _Refusal("UNKNOWN", "INVALID_METHOD_INDEX")
    if not isinstance(index, dict) or index["schema"] != _METHOD_INDEX_SCHEMA:
        raise _Refusal("UNSUPPORTED", "EXPECTED_METHOD_INDEX_V1")
    try:
        _validate_source_index(index)
    except _UnsupportedSourceFormat as failure:
        raise _Refusal("UNSUPPORTED", str(failure)) from None
    except (KeyError, RecursionError, TypeError, ValueError):
        raise _Refusal("UNKNOWN", "INVALID_METHOD_INDEX") from None

    try:
        _validate_call_provenance(index)
    except _UnsupportedSourceFormat as failure:
        raise _Refusal("UNSUPPORTED", str(failure)) from None
    except (KeyError, ValueError):
        raise _Refusal("UNKNOWN", "INVALID_INDEX_PROVENANCE") from None


def _query(index, key, lookup):
    _check_index_provenance(index)
    lookup = dict(lookup, require_display_approval=True)
    declaration = _project_declaration(lookup_declaration_from_source(index, key, **lookup))
    status = declaration["status"]
    if status not in {"MATCHED", "PARTIAL"}:
        reason = declaration["reason"]
        if reason == "INVALID_JAVAPARSER_EVIDENCE":
            raise _Refusal("UNSUPPORTED", reason)
        raise _Refusal(status if status in {"MISMATCH", "UNSUPPORTED"} else "UNKNOWN", reason)
    provenance = dict(_source_provenance(index), buildIdentity=index["buildIdentity"])
    parser = index["staticEvidence"]["javaparser"]
    if "kind" not in parser or "calls" not in parser:
        raise _Refusal("UNKNOWN", "JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE")
    if parser["kind"] != "declaration-resolution" or not isinstance(parser["calls"], list):
        raise _Refusal("UNSUPPORTED", "INVALID_JAVAPARSER_CALL_EVIDENCE")
    if any(field in parser and not isinstance(parser[field], list) for field in ("unresolved", "excluded")):
        raise _Refusal("UNSUPPORTED", "INVALID_JAVAPARSER_CALL_DIAGNOSTICS")
    # The JavaParser producer rejects a publication with no included calls.
    if not parser["calls"]:
        raise _Refusal("UNKNOWN", "JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE")
    verified_paths = _verified_source_paths(index)
    inventory_unavailable = verified_paths is None and "sourceFiles" in index["input"]
    displays = _source_display_records(index, lookup["approved_source_display"])
    display_paths = _source_display_paths(index, displays, lookup["approved_source_paths"])
    source_paths = frozenset() if inventory_unavailable else verified_paths
    source_file = partial(_source_file, source_paths=source_paths,
                          allow_groups=("sourceFiles" not in index["input"]
                                        and index["input"].get("sourcePathPolicy") == _SOURCE_PATH_POLICY))
    calls, reasons = _direct_calls(index, parser, key, lookup, declaration, source_file, display_paths)
    if inventory_unavailable:
        reasons.add("SOURCE_PATH_PROVENANCE_UNAVAILABLE")
    if display_paths is None:
        reasons.add("SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE")
    if status == "PARTIAL":
        reasons.add("ENTRY_DECLARATION_UNAVAILABLE")
    if any(not _has_body(row) for row in parser["methods"] if _record_key(row) == key):
        reasons.add("ENTRY_BODY_UNAVAILABLE")
    return {"status": "PARTIAL" if reasons else ("FOUND" if calls else "EMPTY"),
            "observation": OBSERVATION, "reasons": sorted(reasons), "callLimit": CALL_LIMIT,
            "entry": dict(zip(METHOD_FIELDS, key)), "entryDeclaration": declaration,
            "provenance": provenance, "calls": calls}


def main(argv=None):
    parser = _Parser(prog="python3 -m jjamtong.tools.method_evidence.static_call_map",
                     description=__doc__, allow_abbrev=False,
                     epilog=("For read-only operation, use sh jjamtong/tools/method_evidence/run_static_call_map.sh "
                             "or start Python with -B or PYTHONDONTWRITEBYTECODE=1."))
    parser.add_argument("--approval", metavar="JSON",
                        help="Separately approved build, run ID, index digest and optional display scope")
    parser.add_argument("--method", nargs=4, metavar=("MODULE", "CLASS", "NAME", "DESCRIPTOR"),
                        help="Exact JVM method key")
    try:
        args = parser.parse_args(argv)
        approval = _parse_approval(args.approval)
        if args.method is None:
            raise _Refusal("UNKNOWN", "METHOD_NOT_PROVIDED")
        key = _method_key(dict(zip(METHOD_FIELDS, args.method)))
        if key is None:
            raise _Refusal("UNSUPPORTED", "INVALID_METHOD_KEY")
        if key[0] != approval["approved_build_identity"]["module"]:
            raise _Refusal("MISMATCH", "METHOD_MODULE_MISMATCH")
        result = _query(_read_index(sys.stdin.buffer), key, approval)
    except _Refusal as refusal:
        print(json.dumps(refusal.outcome, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
