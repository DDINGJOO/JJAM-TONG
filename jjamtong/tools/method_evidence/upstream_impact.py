"""Find upstream static call paths in one independently approved Java method index."""
from __future__ import annotations

import argparse
from collections import defaultdict, deque
from hashlib import sha256
import json
import os
import stat
import sys
from typing import Any

from .call_target_delta import (
    _endpoint,
    _includes_class,
    _known_text_setting,
    _method,
    _package_name,
    _text,
    _wala_call_owner_known,
    _wala_declarations,
    _wala_destination_issue,
    _wala_entrypoints_known,
    _wala_policy,
    _wala_possible_modes,
    _wala_target_issue,
    _WALA_ENTRYPOINT_POLICIES,
    _WALA_SYNTHETIC_ROOTS,
)
from .evidence import BUILD_FIELDS, HEX64, IDENTIFIER, MAX_BYTES, build_identity, validate_index

METHOD_FIELDS = ("module", "class", "name", "descriptor")
REF_FIELDS = ("analysisRunId", "indexSha256")
WALA_RECORDS = "staticEvidence.wala"
MAX_DEPTH = 12
MAX_CALLERS = 100
OBSERVATION = "NOT_COLLECTED"


class _Refusal(Exception):
    def __init__(self, status, reason):
        self.outcome = {"status": status, "reason": reason, "observation": OBSERVATION}


def _required(record, fields, reason):
    if record is None:
        raise _Refusal("UNKNOWN", reason)
    if not isinstance(record, dict):
        raise _Refusal("UNSUPPORTED", reason)
    if any(record.get(field) is None for field in fields):
        raise _Refusal("UNKNOWN", reason)
    return record


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _build(record, reason):
    _required(record, BUILD_FIELDS, reason)
    try:
        identity = build_identity(record)
    except ValueError:
        raise _Refusal("UNSUPPORTED", reason) from None
    if not all(map(_text, identity.values())):
        raise _Refusal("UNSUPPORTED", reason)
    return identity


def _ref(record, reason):
    _required(record, REF_FIELDS, reason)
    if not _matches(IDENTIFIER, record["analysisRunId"]) or not _matches(HEX64, record["indexSha256"]):
        raise _Refusal("UNSUPPORTED", reason)
    return {field: record[field] for field in REF_FIELDS}


def _scope(record, reason):
    _required(record, ("includePackage", "excludedPackages"), reason)
    include, excluded = record["includePackage"], record["excludedPackages"]
    if not _package_name(include) or not isinstance(excluded, list) or not all(map(_package_name, excluded)):
        raise _Refusal("UNSUPPORTED", reason)
    return include, frozenset(excluded)


def _approval(record) -> dict[str, Any]:
    fields = ("publicationSha256", "buildIdentity", "indexRef", "configSha256", "scope")
    reason = "READ_APPROVAL_INCOMPLETE_OR_INVALID"
    _required(record, fields, reason)
    if any(not _matches(HEX64, record[field]) for field in ("publicationSha256", "configSha256")):
        raise _Refusal("UNSUPPORTED", reason)
    return dict(
        {field: record[field] for field in ("publicationSha256", "configSha256")},
        buildIdentity=_build(record["buildIdentity"], reason), indexRef=_ref(record["indexRef"], reason),
        scope=_scope(record["scope"], reason),
    )


def _verify_pins(build, ref, config_sha, approval):
    for actual, field, reason in (
        (build, "buildIdentity", "BUILD_IDENTITY_MISMATCH"),
        (ref, "indexRef", "INDEX_REFERENCE_MISMATCH"),
        (config_sha, "configSha256", "INDEX_CONFIGURATION_MISMATCH"),
    ):
        if actual != approval[field]:
            raise _Refusal("MISMATCH", reason)


def _selection(comparison, side, approval):
    reason = "COMPARISON_SELECTION_INCOMPLETE_OR_INVALID"
    build_field, ref_field = side + "Build", side + "Ref"
    _required(comparison, ("basis", "analyzer", "caller", build_field, ref_field, "indexConfigSha256"), reason)
    if comparison["basis"] != "static-candidates" or comparison["analyzer"] != "wala":
        raise _Refusal("UNSUPPORTED", "EXPECTED_WALA_COMPARISON")
    configs = _required(comparison["indexConfigSha256"], (side,), reason)
    if not _matches(HEX64, configs[side]):
        raise _Refusal("UNSUPPORTED", reason)
    _verify_pins(_build(comparison[build_field], reason), _ref(comparison[ref_field], reason),
                 configs[side], approval)
    _required(comparison["caller"], METHOD_FIELDS, reason)
    try:
        key = _method(comparison["caller"], "selected caller")
    except ValueError:
        raise _Refusal("UNSUPPORTED", "INVALID_CALLER_IDENTITY") from None
    if key[0] != approval["buildIdentity"]["module"] or not _includes_class(key[1], *approval["scope"]):
        raise _Refusal("MISMATCH", "APPROVED_SCOPE_MISMATCH")
    return key


def _read(path, label):
    if not path:
        raise _Refusal("UNKNOWN", label + "_MISSING")
    if not hasattr(os, "O_NONBLOCK"):
        raise _Refusal("UNSUPPORTED", "NONBLOCKING_LOCAL_FILE_OPEN_UNAVAILABLE")
    try:
        # One descriptor is used for the type check, byte digest and JSON input.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise _Refusal("UNSUPPORTED", label + "_EXPECTED_REGULAR_FILE")
            with open(fd, "rb", closefd=False) as stream:
                payload = stream.read(MAX_BYTES + 1)
        finally:
            os.close(fd)
    except PermissionError:
        raise _Refusal("ACCESS_RESTRICTED", label + "_ACCESS_RESTRICTED") from None
    except (OSError, ValueError):
        raise _Refusal("UNKNOWN", label + "_UNREADABLE") from None
    if len(payload) > MAX_BYTES:
        raise _Refusal("UNSUPPORTED", label + "_BYTE_LIMIT")
    return payload


def _unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def _invalid_constant(_):
    raise ValueError("invalid JSON constant")


def _decode(payload, label):
    try:
        return json.loads(payload.decode("utf-8") if isinstance(payload, bytes) else payload,
                          object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise _Refusal("UNSUPPORTED", label + "_INVALID_JSON") from None


def _approved_publication(path, approval):
    payload = _read(path, "INDEX")
    if sha256(payload).hexdigest() != approval["publicationSha256"]:
        raise _Refusal("MISMATCH", "PUBLICATION_DIGEST_MISMATCH")
    index = _decode(payload, "INDEX")
    if not isinstance(index, dict) or index.get("schema") != "jjamtong.method-index.v1":
        raise _Refusal("UNSUPPORTED", "EXPECTED_METHOD_INDEX_V1")
    reason = "INDEX_PROVENANCE_INCOMPLETE_OR_INVALID"
    _required(index, ("buildIdentity", "configSha256", "config", "methods", "input"), reason)
    identity = _build(index["buildIdentity"], reason)
    if not _matches(HEX64, index["configSha256"]):
        raise _Refusal("UNSUPPORTED", reason)
    _verify_pins(identity, _ref(index, reason), index["configSha256"], approval)
    config = _required(index["config"], ("schema", "scope"), reason)
    if not _known_text_setting(config["schema"]):
        raise _Refusal("UNKNOWN", reason)
    if config["schema"] != "jjamtong.methods.v1":
        raise _Refusal("UNSUPPORTED", "EXPECTED_METHODS_V1_ANALYSIS")
    if _scope(config["scope"], reason) != approval["scope"]:
        raise _Refusal("MISMATCH", "APPROVED_SCOPE_MISMATCH")
    inputs = _required(index["input"], ("artifactSha256",), reason)
    if not _matches(HEX64, inputs["artifactSha256"]):
        raise _Refusal("UNSUPPORTED", reason)
    if inputs["artifactSha256"] != identity["artifactSha256"]:
        raise _Refusal("MISMATCH", "ANALYSIS_ARTIFACT_MISMATCH")
    if not isinstance(index["methods"], list):
        raise _Refusal("UNSUPPORTED", "INDEX_INVENTORY_INVALID")
    if not index["methods"]:
        raise _Refusal("UNKNOWN", "INDEX_INVENTORY_MISSING")
    try:
        validate_index(index)
    except (ValueError, RecursionError):
        raise _Refusal("MISMATCH", "INDEX_INTEGRITY_MISMATCH") from None
    return index


def _wala_provenance(index):
    reason = "WALA_PROVENANCE_INCOMPLETE_OR_INVALID"
    static = _required(index.get("staticEvidence"), ("wala",), reason)
    settings = ("version", "algorithm", "reflectionPolicy")
    fields = (*settings, "kind", "applicationOnly", "reachability")
    tool = _required(static["wala"], fields, reason)
    tools = _required(index["config"].get("tools"), ("wala",), reason)
    copied = _required(tools["wala"], settings, reason)
    provenance = _required(index.get("provenance"), ("adapterVersion",), reason)
    adapter = _required(index["config"], ("adapter",), reason)["adapter"]
    known_text = (adapter, provenance["adapterVersion"], *(tool[field] for field in fields if field != "applicationOnly"),
                  *(copied[field] for field in settings))
    if not all(map(_known_text_setting, known_text)):
        raise _Refusal("UNKNOWN", reason)
    if adapter != provenance["adapterVersion"] or any(tool[field] != copied[field] for field in settings):
        raise _Refusal("MISMATCH", "WALA_PROVENANCE_MISMATCH")
    if (tool["kind"] != "static-possible-call" or tool["algorithm"] != "CHA" or tool["applicationOnly"] is not True
            or tool["reflectionPolicy"] != "not-inferred" or tool["reachability"] not in _WALA_ENTRYPOINT_POLICIES.values()):
        raise _Refusal("UNSUPPORTED", "UNSUPPORTED_WALA_CONFIGURATION")
    return tool, dict({field: tool[field] for field in fields}, name="wala", adapterVersion=adapter)


def _incoming(index, tool, selected, scope):
    _required(tool, ("methods", "calls"), "WALA_GRAPH_NOT_COLLECTED")
    if not isinstance(tool["methods"], list) or not isinstance(tool["calls"], list):
        raise _Refusal("UNSUPPORTED", "INVALID_WALA_GRAPH")
    if not tool["methods"] or not tool["calls"]:
        raise _Refusal("UNKNOWN", "WALA_GRAPH_NOT_COLLECTED")
    declarations, inventory = _wala_declarations(tool["methods"], index["methods"])
    module = selected[0]
    try:
        policy = _wala_policy(index, tool, module, "approved")
        # The verified reachability setting narrows the approved index to one mode.
        policy["entrypointPolicy"] = next(iter(_wala_possible_modes(policy)))
    except ValueError:
        raise _Refusal("MISMATCH", "WALA_PROVENANCE_MISMATCH") from None
    # Unlike a delta comparison, this query needs evidence for every root
    # inside the approved scope. Ambiguous endpoints are excluded per hop.
    if (any(root[0] != module or not _includes_class(root[1], *scope) for root in policy["entrypoints"])
            or (policy["entrypointPolicy"] == _WALA_SYNTHETIC_ROOTS and None in declarations)
            or not _wala_entrypoints_known(policy, declarations, inventory, require_unique_roots=False)):
        raise _Refusal("UNKNOWN", "WALA_ENTRYPOINTS_UNKNOWN")

    issue = _wala_destination_issue(selected, declarations, inventory)
    if issue == "TARGET_NOT_INDEXED":
        raise _Refusal("UNKNOWN", "SELECTED_CALLER_NOT_INDEXED")
    if issue:
        return {}, {"SELECTED_CALLER_" + issue.removeprefix("TARGET_"): WALA_RECORDS + ".methods"}

    # Unresolved edges anywhere in the approved graph can hide an ancestor.
    evidence = {}
    if None in declarations or None in inventory:
        evidence["INVENTORY_UNKNOWN"] = "methods" if None in inventory else WALA_RECORDS + ".methods"
    if any(count > 1 for count in inventory.values()):
        evidence["DECLARATION_AMBIGUOUS"] = "methods"
    elif any(len(rows) > 1 for rows in declarations.values()):
        evidence["DECLARATION_AMBIGUOUS"] = WALA_RECORDS + ".methods"
    for field, reason in (("unresolved", "UNRESOLVED_CALLS"), ("excluded", "EXCLUDED_EVIDENCE")):
        records = tool.get(field)
        if not isinstance(records, list):
            evidence.setdefault("DIAGNOSTICS_NOT_COLLECTED", f"{WALA_RECORDS}.{field}")
        elif records:
            evidence[reason] = f"{WALA_RECORDS}.{field}[0]"

    incoming = defaultdict(dict)
    for position, record in enumerate(tool["calls"]):
        location = f"{WALA_RECORDS}.calls[{position}]"
        owner = _endpoint(record.get("caller")) if isinstance(record, dict) else None
        if not _wala_call_owner_known(owner, module, scope, declarations, inventory):
            evidence.setdefault("CALL_OWNER_UNKNOWN", location)
            continue
        target = _endpoint(record.get("target"))
        issue = _wala_target_issue(record, target, module, scope, declarations, inventory)
        if issue:
            evidence.setdefault(issue, location)
            continue
        site = record.get("bytecodeIndex")
        if type(site) is not int or site < 0:
            evidence.setdefault("CALL_SITE_UNKNOWN", location)
            continue
        # Each hop needs one original WALA site. Choose the lowest program
        # counter, then the first index record at that counter.
        edges = incoming[target]
        if owner not in edges or site < edges[owner][0]:
            edges[owner] = (site, position)
    return incoming, evidence


def _paths(incoming, selected, max_depth, max_callers):
    # Breadth-first search over incoming edges fixes a shortest suffix at
    # first discovery. Keep only that suffix, including in cyclic graphs.
    next_hop = {}
    pending = deque([(selected, 0)])
    evidence = {}
    while pending:
        target, depth = pending.popleft()
        for caller in sorted(incoming.get(target, {})):
            if caller == selected or caller in next_hop:
                continue
            if depth == max_depth:
                evidence["MAX_DEPTH_REACHED"] = "limits.maxDepth"
                break
            if len(next_hop) == max_callers:
                evidence["MAX_CALLERS_REACHED"] = "limits.maxCallers"
                pending.clear()
                break
            next_hop[caller] = target
            pending.append((caller, depth + 1))

    paths = []
    for caller in next_hop:
        methods, edges = [dict(zip(METHOD_FIELDS, caller))], []
        owner = caller
        while owner != selected:
            target = next_hop[owner]
            site, position = incoming[target][owner]
            edges.append({"analyzer": "wala", "kind": "possible-call", "bytecodeIndex": site, "recordIndex": position})
            methods.append(dict(zip(METHOD_FIELDS, target)))
            owner = target
        paths.append({"caller": methods[0], "methods": methods, "edges": edges})
    return paths, evidence


def upstream_impact(path, comparison, approval, side, *, max_depth=MAX_DEPTH, max_callers=MAX_CALLERS):
    """Verify a selected side and return at most one shortest path per distinct upstream caller."""
    try:
        if side is None:
            raise _Refusal("UNKNOWN", "SIDE_MISSING")
        if side not in ("before", "after"):
            raise _Refusal("UNSUPPORTED", "INVALID_SIDE")
        if not all(type(value) is int and 1 <= value <= limit for value, limit in
                   ((max_depth, MAX_DEPTH), (max_callers, MAX_CALLERS))):
            raise _Refusal("UNSUPPORTED", "INVALID_SEARCH_BUDGET")
        allowed = _approval(approval)
        selected = _selection(comparison, side, allowed)
        index = _approved_publication(path, allowed)
        tool, analyzer = _wala_provenance(index)
        incoming, graph_evidence = _incoming(index, tool, selected, allowed["scope"])
    except _Refusal as failure:
        return failure.outcome

    paths, search_evidence = _paths(incoming, selected, max_depth, max_callers)
    evidence = {**graph_evidence, **search_evidence}
    return {
        "status": "PARTIAL" if evidence else "FOUND" if paths else "NO_PATH",
        "reasons": sorted(evidence),
        "reasonEvidence": evidence,
        "basis": "static-candidates",
        "observation": OBSERVATION,
        "side": side,
        "selected": dict(zip(METHOD_FIELDS, selected)),
        "provenance": {
            "buildIdentity": allowed["buildIdentity"],
            "indexRef": allowed["indexRef"],
            "schema": index["schema"],
            "analysisSchema": index["config"]["schema"],
            "publicationSha256": allowed["publicationSha256"],
            "configSha256": allowed["configSha256"],
            "scope": {"module": selected[0], "includePackage": allowed["scope"][0],
                      "excludedPackages": sorted(allowed["scope"][1])},
            "analyzer": analyzer,
        },
        "limits": {"maxDepth": max_depth, "maxCallers": max_callers},
        "paths": paths,
    }


class _Arguments(argparse.ArgumentParser):
    def error(self, message):
        # Argparse normally echoes user-supplied paths and arguments.
        print(json.dumps(_Refusal("UNSUPPORTED", "INVALID_ARGUMENTS").outcome))
        self.exit(2)


def main(argv=None):
    parser = _Arguments(description=__doc__, allow_abbrev=False)
    parser.add_argument("--comparison", action="append", help="local JSON from compare_call_targets_from_indexes")
    parser.add_argument("--index", action="append", help="one authorized local jjamtong.method-index.v1")
    parser.add_argument("--approval", action="append", help="independently verified JSON approval object")
    parser.add_argument("--side", action="append", choices=("before", "after"))
    parser.add_argument("--max-depth", type=int, default=MAX_DEPTH)
    parser.add_argument("--max-callers", type=int, default=MAX_CALLERS)
    args = parser.parse_args(argv)
    if any(values and len(values) != 1 for values in (args.comparison, args.index, args.approval, args.side)):
        parser.error("expected one comparison, index, approval and side")
    try:
        approval = _decode(args.approval[0], "APPROVAL") if args.approval else None
        if approval is None:
            raise _Refusal("UNKNOWN", "READ_APPROVAL_INCOMPLETE_OR_INVALID")
        comparison = _decode(_read(args.comparison[0] if args.comparison else None, "COMPARISON"), "COMPARISON")
        result = upstream_impact(args.index[0] if args.index else None, comparison, approval,
                                 args.side[0] if args.side else None, max_depth=args.max_depth, max_callers=args.max_callers)
    except _Refusal as failure:
        result = failure.outcome
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in ("FOUND", "NO_PATH", "PARTIAL") else 2


if __name__ == "__main__":
    sys.exit(main())
