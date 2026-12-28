"""Read one approved Java publication and find separate static call paths."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from functools import partial
import hashlib
import json
import os
import re
import stat
from typing import Any, Optional, Sequence

from jjamtong.tools.method_evidence.evidence import BUILD_FIELDS, HEX64, build_identity, digest

from .publication import MAX_BYTES, has_graph_inventory

SCHEMA = "jjamtong.methods.v1"
METHOD_FIELDS = ("module", "class", "name", "descriptor")
APPROVAL_FIELDS = {"analysisSha256", "buildIdentity", "scope", "sourceTreeSha256", "configSha256"}
PROVENANCE_FIELDS = {"adapterVersion", "javaVersion", "javaVendor", "maximumBytecodeRelease", "dependencyMode"}
COLLECTIONS = {"methods", "calls", "unresolved", "excluded"}
TOOL_FIELDS = {
    "javaparser": {"kind", "version", "languageLevel"},
    "wala": {"kind", "version", "algorithm", "entrypoints", "reflectionPolicy", "applicationOnly", "reachability"},
}
EDGE_KINDS = {"javaparser": {"declared-call", "declared-constructor-call"}, "wala": {"possible-call"}}
GAP_REASONS = {
    "call-resolution-failed", "constructor-resolution-failed", "declaration-resolution-failed",
    "lambda-body-not-attributed-to-enclosing-method", "method-reference-not-expanded", "native-body-unavailable",
    "no-body-declaration", "no-included-CHA-target", "reflection-target-not-inferred",
}
MAX_DEPTH, MAX_PATHS, MAX_EDGE_VISITS = 12, 20, 10_000
WORD = r"[^.\s/;\\\[\]()<>\x00-\x1f\x7f:]+"
CLASS_NAME = re.compile(rf"{WORD}(?:\.{WORD})*")
METHOD_NAME = re.compile(rf"(?:{WORD}|<init>|<clinit>)")
FIELD_TYPE = rf"\[*(?:[BCDFIJSZ]|L{WORD}(?:/{WORD})*;)"
DESCRIPTOR = re.compile(rf"\((?:{FIELD_TYPE})*\)(?:V|{FIELD_TYPE})")
VERSION = re.compile(r"[\w.+-]{1,120}")
MethodKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class MethodRef:
    publication: str
    index: int


@dataclass
class _Graph:
    declarations: set[MethodKey]
    endpoints: set[MethodKey]
    edges: dict[MethodKey, dict[MethodKey, str]]
    neighbors: dict[MethodKey, list[MethodKey]]
    reasons: set[str]
    reachability: Optional[dict[MethodKey, bool]]


def _outcome(status, reason):
    return {"status": status, "reason": reason, "observation": "NOT_COLLECTED"}


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _invalid_constant(_):
    raise ValueError("invalid JSON constant")


def _decode(value):
    return json.loads(value, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= 4096 and value.strip() == value
            and value.isprintable())


def _matches(pattern, value):
    return _text(value) and pattern.fullmatch(value) is not None


def _identity(value):
    if not isinstance(value, dict) or not all(_text(value.get(field)) for field in BUILD_FIELDS):
        raise ValueError("invalid build identity")
    return build_identity(value)


def _scope(value) -> Optional[dict]:
    if (isinstance(value, dict) and value.keys() == {"includePackage", "excludedPackages"}
            and _matches(CLASS_NAME, value["includePackage"]) and isinstance(value["excludedPackages"], list)
            and all(_matches(CLASS_NAME, package) for package in value["excludedPackages"])):
        return value
    return None


def _key(parts: Sequence[Any]) -> Optional[MethodKey]:
    module, owner, name, descriptor = parts
    # Module IDs may be relative, including Gradle's colon-separated names.
    if (not _text(module) or "\\" in module or ":/" in module
            or any(part in ("", ".", "..") for part in module.split("/"))
            or not _matches(CLASS_NAME, owner) or not _matches(METHOD_NAME, name)
            or not _matches(DESCRIPTOR, descriptor)
            or (name == "<init>" and not descriptor.endswith(")V"))
            or (name == "<clinit>" and descriptor != "()V")):
        return None
    return module, owner, name, descriptor


def _record_key(row: Any) -> Optional[MethodKey]:
    if isinstance(row, dict):
        return _key(tuple(row.get(field) for field in METHOD_FIELDS))
    return None


def _in_scope(module, include, excluded, key):
    owner = key[1]
    if key[0] != module or (owner != include and not owner.startswith(include + ".")):
        return False
    while excluded and owner:
        if owner in excluded:
            return False
        owner = owner.rpartition(".")[0]
    return True


def _configuration(body, scope, module, allowed):
    provenance, tools = body.get("provenance"), body.get("tools")
    if (not isinstance(provenance, dict) or provenance.keys() != PROVENANCE_FIELDS
            or not all(_text(provenance[field]) for field in PROVENANCE_FIELDS - {"maximumBytecodeRelease"})
            or type(provenance["maximumBytecodeRelease"]) is not int
            or not isinstance(tools, dict) or tools.keys() != TOOL_FIELDS.keys()):
        raise ValueError("missing or invalid analysis provenance")
    settings = {}
    for name, fields in TOOL_FIELDS.items():
        tool = tools[name]
        if not isinstance(tool, dict) or tool.keys() - COLLECTIONS != fields or not _matches(VERSION, tool["version"]):
            raise ValueError("missing or invalid analyzer provenance")
        settings[name] = {field: tool[field] for field in fields}

    parser, wala = settings["javaparser"], settings["wala"]
    if any(value is None for fields in settings.values() for value in fields.values()):
        raise ValueError("missing analyzer settings")
    boot = provenance["dependencyMode"] == "boot-nested-libraries-from-exact-artifact"
    supported = (
        provenance["dependencyMode"] in ("published-Maven-Central-binaries", "boot-nested-libraries-from-exact-artifact")
        and provenance["maximumBytecodeRelease"] == (21 if boot else 17)
        and parser["kind"] == "declaration-resolution" and parser["languageLevel"] == ("JAVA_21" if boot else "JAVA_17")
        and wala["kind"] == "static-possible-call" and wala["algorithm"] == "CHA" and wala["applicationOnly"] is True
        and wala["reflectionPolicy"] == "not-inferred"
        and wala["reachability"] == ("all-included-concrete-methods-as-synthetic-roots" if boot
                                     else "entrypoint-reachable-call-edges-only")
    )
    if not supported:
        return None
    entrypoints = wala["entrypoints"]
    if not isinstance(entrypoints, list) or not entrypoints or (not boot and len(entrypoints) != 1):
        raise ValueError("missing or invalid WALA entrypoints")
    for row in entrypoints:
        key = _record_key(row)
        # Plain-JAR roots may be outside the queried package. Boot roots are
        # selected from included concrete methods by the producer.
        if (key is None or row.keys() != set(METHOD_FIELDS) or key[0] != module
                or (boot and not allowed(key)) or (not boot and key[2:] != ("main", "([Ljava/lang/String;)V"))):
            raise ValueError("invalid WALA entrypoint identity")
    return {"schema": SCHEMA, "scope": scope, "provenance": provenance, "tools": settings}


def _graph(tool, name, allowed):
    reasons: set[str] = set()
    inventory: Counter[MethodKey] = Counter()
    reachability: Optional[dict[MethodKey, bool]] = {} if name == "wala" else None
    for row in tool["methods"]:
        key = _record_key(row)
        if key is not None and allowed(key):
            inventory[key] += 1
            if reachability is not None and isinstance(row.get("reachable"), bool):
                reachability[key] = row["reachable"]
        else:
            reasons.add("INVALID_OR_OUT_OF_SCOPE_METHOD")
    if any(count > 1 for count in inventory.values()):
        reasons.add("AMBIGUOUS_METHOD")

    declarations = {key for key, count in inventory.items() if count == 1}
    resolved_targets: set[MethodKey] = set()
    edges: defaultdict[MethodKey, dict[MethodKey, str]] = defaultdict(dict)
    kinds = EDGE_KINDS[name]
    for row in tool["calls"]:
        kind = row.get("kind") if isinstance(row, dict) else None
        if not isinstance(kind, str) or kind not in kinds:
            reasons.add("INVALID_STATIC_CALL")
            continue
        caller, target = _record_key(row.get("caller")), _record_key(row.get("target"))
        if caller is None or target is None or caller not in declarations or not allowed(target):
            reasons.add("CALL_ENDPOINT_NOT_UNIQUELY_INDEXED")
            continue
        constructor_call = kind == "declared-constructor-call"
        if name == "javaparser" and (constructor_call != (target[2] == "<init>") or target[2] == "<clinit>"):
            reasons.add("INVALID_STATIC_CALL")
            continue
        if target not in declarations:
            # A resolved JavaParser call can identify an implicit source member.
            # Only the declaration inventory can establish a caller to expand.
            if name != "javaparser" or inventory[target]:
                reasons.add("CALL_ENDPOINT_NOT_UNIQUELY_INDEXED")
                continue
            resolved_targets.add(target)
        if reachability is not None:
            caller_reached = reachability.get(caller) is True
            target_reached = reachability.get(target) is True
            if not caller_reached:
                reasons.add("WALA_CALLER_REACHABILITY_UNCONFIRMED")
            if not target_reached:
                reasons.add("WALA_TARGET_REACHABILITY_UNCONFIRMED")
            if not (caller_reached and target_reached):
                continue
        edges[caller][target] = kind

    gaps = tool.get("unresolved")
    if not isinstance(gaps, list):
        reasons.add("RESOLUTION_DIAGNOSTICS_UNAVAILABLE")
    else:
        for row in gaps:
            reason = row.get("reason") if isinstance(row, dict) else None
            reasons.add(reason if isinstance(reason, str) and reason in GAP_REASONS else "UNCLASSIFIED_RESOLUTION_GAP")
    neighbors = {caller: sorted(targets) for caller, targets in edges.items()}
    return _Graph(declarations, declarations | resolved_targets, edges, neighbors, reasons, reachability)


def _walk(neighbors: dict[MethodKey, list[MethodKey]], start: MethodKey, end: MethodKey,
          max_depth: int, max_paths: int):
    # Breadth-first traversal of simple paths. A return to the start is allowed
    # as the final hop when the query asks about a cycle.
    queue: deque[tuple[MethodKey, ...]] = deque([(start,)])
    paths: list[tuple[MethodKey, ...]] = []
    reasons: set[str] = set()
    visits = 0
    while queue:
        route = queue.popleft()
        for target in neighbors.get(route[-1], []):
            visits += 1
            if visits > MAX_EDGE_VISITS:
                return paths, reasons | {"EDGE_VISIT_LIMIT"}
            if target in route and target != end:
                continue
            if len(route) > max_depth:
                reasons.add("DEPTH_LIMIT")
                continue
            if target == end:
                if len(paths) == max_paths:
                    return paths, reasons | {"PATH_LIMIT"}
                paths.append((*route, target))
            else:
                queue.append((*route, target))
    return paths, reasons


def _render_graph(graph: _Graph, other: _Graph, source, start, end, max_depth, max_paths):
    if start not in graph.endpoints or end not in graph.endpoints:
        return {"status": "UNKNOWN", "source": source,
                "reasons": sorted(graph.reasons | {"ENDPOINT_NOT_UNIQUELY_INDEXED"})}
    if start not in graph.declarations:
        coverage_gap = "START_DECLARATION_UNAVAILABLE"
    elif graph.reachability is not None and graph.reachability.get(start) is not True:
        coverage_gap = ("START_OUTSIDE_WALA_REACHABILITY" if graph.reachability.get(start) is False
                        else "START_WALA_REACHABILITY_UNAVAILABLE")
    else:
        coverage_gap = None
    if coverage_gap is not None:
        return {"status": "PARTIAL", "source": source, "reasons": sorted(graph.reasons | {coverage_gap}), "paths": []}
    paths, limits = _walk(graph.neighbors, start, end, max_depth, max_paths)
    rendered = []
    for path in paths:
        hops = []
        for caller, target in zip(path, path[1:]):
            edge: dict[str, Any] = {"kind": graph.edges[caller][target]}
            if target in other.edges.get(caller, {}):
                edge["commonEvidence"] = ["javaparser", "wala"]
            hops.append(edge)
        rendered.append({"methods": [dict(zip(METHOD_FIELDS, key)) for key in path], "edges": hops})
    reasons = graph.reasons | limits
    return {"status": "PARTIAL" if reasons else "FOUND" if paths else "NO_PATH",
            "source": source, "reasons": sorted(reasons), "paths": rendered}


def _compare(body, approval, start, end, max_depth, max_paths, page=None) -> dict[str, Any]:
    if not isinstance(body, dict) or body.get("schema") != SCHEMA:
        return _outcome("UNSUPPORTED", "EXPECTED_METHODS_V1_PUBLICATION")
    if body.get("status") != "complete-with-limitations":
        return _outcome("UNKNOWN", "COMPLETE_PUBLICATION_NOT_CONFIRMED")
    inputs, scope = body.get("input"), _scope(body.get("scope"))
    try:
        build = _identity(body.get("metadata"))
    except ValueError:
        return _outcome("UNKNOWN", "BUILD_PROVENANCE_UNAVAILABLE")
    if not _text(body.get("module")) or not isinstance(inputs, dict) or scope is None:
        return _outcome("UNKNOWN", "INPUT_PROVENANCE_UNAVAILABLE")
    for field in ("artifactSha256", "sourceTreeSha256", "metadataInputSha256", "classInputSha256"):
        if not _matches(HEX64, inputs.get(field)):
            return _outcome("UNKNOWN", "INPUT_PROVENANCE_UNAVAILABLE")
    if (build != approval["buildIdentity"] or body["module"] != build["module"]
            or inputs["artifactSha256"] != build["artifactSha256"]):
        return _outcome("MISMATCH", "BUILD_IDENTITY_MISMATCH")
    if inputs["sourceTreeSha256"] != approval["sourceTreeSha256"]:
        return _outcome("MISMATCH", "SOURCE_TREE_MISMATCH")
    allowed = partial(_in_scope, build["module"], scope["includePackage"], frozenset(scope["excludedPackages"]))
    if scope != approval["scope"] or any(isinstance(key, tuple) and not allowed(key) for key in (start, end)):
        return _outcome("MISMATCH", "APPROVED_SCOPE_MISMATCH")
    try:
        configuration = _configuration(body, scope, build["module"], allowed)
        if configuration is None:
            return _outcome("UNSUPPORTED", "UNSUPPORTED_ANALYZER_CONFIGURATION")
        config_sha = digest(configuration)
    except (ValueError, RecursionError):
        return _outcome("UNKNOWN", "ANALYZER_PROVENANCE_UNAVAILABLE")
    if config_sha != approval["configSha256"]:
        return _outcome("MISMATCH", "ANALYSIS_CONFIGURATION_MISMATCH")
    if (configuration["provenance"]["dependencyMode"] == "published-Maven-Central-binaries"
            and inputs["classInputSha256"] != inputs["artifactSha256"]):
        return _outcome("MISMATCH", "CLASS_INPUT_MISMATCH")

    names = tuple(TOOL_FIELDS)
    tools = body["tools"]
    if any(not has_graph_inventory(tools[name]) for name in names):
        return _outcome("UNKNOWN", "GRAPH_EVIDENCE_UNAVAILABLE")
    if page is None and (start is None or end is None):
        return _outcome("UNKNOWN", "PATH_UNAVAILABLE")
    graphs = {name: _graph(tools[name], name, allowed) for name in names}
    if page is not None or isinstance(start, MethodRef):
        keys = sorted(set.union(*(graph.endpoints for graph in graphs.values())))
        if page is not None:
            search, offset = page
            matches = [i for i, key in enumerate(keys) if search in " ".join(key).casefold()]
            indices = matches[offset:offset + PAGE_SIZE]
            reasons = {name: sorted(graph.reasons) for name, graph in graphs.items() if graph.reasons}
            return {"status": "PARTIAL" if reasons else "READY", "reasons": reasons,
                    "methods": [dict(zip(METHOD_FIELDS, keys[i])) for i in indices], "indices": indices,
                    "more": len(matches) > offset + PAGE_SIZE, "analysisSha256": approval["analysisSha256"],
                    "observation": "NOT_COLLECTED"}
        if any(ref.index >= len(keys) for ref in (start, end)):
            return _outcome("UNKNOWN", "ENDPOINT_NOT_UNIQUELY_INDEXED")
        start, end = keys[start.index], keys[end.index]
    if any(not any(key in graph.endpoints for graph in graphs.values()) for key in (start, end)):
        return _outcome("UNKNOWN", "ENDPOINT_NOT_UNIQUELY_INDEXED")
    results = {}
    for name, other in (names, names[::-1]):
        policy = "languageLevel" if name == "javaparser" else "reachability"
        source = {"analyzer": name, **{field: tools[name][field] for field in ("version", "kind", policy)}}
        results[name] = _render_graph(graphs[name], graphs[other], source, start, end, max_depth, max_paths)
    statuses = {result["status"] for result in results.values()}
    status = ("UNKNOWN" if statuses == {"UNKNOWN"} else "PARTIAL" if statuses & {"PARTIAL", "UNKNOWN"}
              else "FOUND" if "FOUND" in statuses else "NO_PATH")
    return {"status": status, "observation": "NOT_COLLECTED", "analyzers": results,
            "provenance": {"schema": SCHEMA, "analysisSha256": approval["analysisSha256"],
                           "artifactSha256": inputs["artifactSha256"], "classInputSha256": inputs["classInputSha256"],
                           "sourceTreeSha256": inputs["sourceTreeSha256"], "configSha256": config_sha},
            "limits": {"maxBytes": MAX_BYTES, "maxDepth": max_depth, "maxPathsPerAnalyzer": max_paths,
                       "maxEdgeVisitsPerAnalyzer": MAX_EDGE_VISITS}}


PAGE_SIZE = 60


def method_page(path, approval, search="", offset=0, *, nofollow=False):
    """List selectable endpoints only after validating the same publication as a path query."""
    if not isinstance(search, str) or len(search) > 256 or type(offset) is not int or not 0 <= offset <= MAX_BYTES:
        raise ValueError("Invalid method page")
    return _read(path, approval, None, None, MAX_DEPTH, MAX_PATHS, (search.strip().casefold(), offset), nofollow)


def call_paths(path, approval, start, end, max_depth=MAX_DEPTH, max_paths=MAX_PATHS, *, nofollow=False):
    """Check caller-supplied approval before reading one bounded publication."""
    return _read(path, approval, start, end, max_depth, max_paths, None, nofollow)


def validate_approval(approval):
    if approval is None or isinstance(approval, dict) and (
            APPROVAL_FIELDS - approval.keys() or any(approval[key] is None for key in APPROVAL_FIELDS)):
        return _outcome("UNKNOWN", "READ_APPROVAL_MISSING")
    if isinstance(approval, dict):
        for value, fields in ((approval.get("buildIdentity"), BUILD_FIELDS),
                              (approval.get("scope"), ("includePackage", "excludedPackages"))):
            if isinstance(value, dict) and any(value.get(field) is None for field in fields):
                return _outcome("UNKNOWN", "READ_APPROVAL_MISSING")
    try:
        if (not isinstance(approval, dict) or approval.keys() != APPROVAL_FIELDS or _scope(approval["scope"]) is None
                or any(not _matches(HEX64, approval[field]) for field in
                       ("analysisSha256", "sourceTreeSha256", "configSha256"))
                or not isinstance(approval["buildIdentity"], dict)
                or approval["buildIdentity"].keys() != set(BUILD_FIELDS)):
            raise ValueError("invalid approval")
        _identity(approval["buildIdentity"])
    except ValueError:
        return _outcome("UNSUPPORTED", "INVALID_READ_APPROVAL")
    return None


def _read(path, approval, start, end, max_depth, max_paths, page, nofollow):
    failure = validate_approval(approval)
    if failure:
        return failure
    approval = dict(approval, buildIdentity=_identity(approval["buildIdentity"]))
    start_key = end_key = None
    if isinstance(start, MethodRef) and isinstance(end, MethodRef):
        if any(ref.publication != approval["analysisSha256"] for ref in (start, end)):
            return _outcome("MISMATCH", "PUBLICATION_DIGEST_MISMATCH")
        if any(type(ref.index) is not int or ref.index < 0 for ref in (start, end)):
            return _outcome("UNSUPPORTED", "INVALID_METHOD_IDENTITY")
        start_key, end_key = start, end
    elif page is None:
        if any(key is None or isinstance(key, (tuple, list)) and (len(key) < 4 or "" in key or None in key)
               for key in (start, end)):
            return _outcome("UNKNOWN", "ENDPOINT_MISSING")
        if (not isinstance(start, (tuple, list)) or not isinstance(end, (tuple, list))
                or len(start) != 4 or len(end) != 4):
            return _outcome("UNSUPPORTED", "INVALID_METHOD_IDENTITY")
        start_key, end_key = _key(start), _key(end)
        if start_key is None or end_key is None:
            return _outcome("UNSUPPORTED", "INVALID_METHOD_IDENTITY")
    if not all(type(budget) is int and 1 <= budget <= limit for budget, limit in
                   ((max_depth, MAX_DEPTH), (max_paths, MAX_PATHS))):
        return _outcome("UNSUPPORTED", "INVALID_SEARCH_BUDGET")
    if not path:
        return _outcome("UNKNOWN", "PUBLICATION_MISSING")
    nonblocking = getattr(os, "O_NONBLOCK", None)
    if nonblocking is None:
        return _outcome("UNSUPPORTED", "NONBLOCKING_LOCAL_FILE_OPEN_UNAVAILABLE")
    try:
        # Do not block on a named pipe or follow a second path obtained from the JSON.
        fd = os.open(path, os.O_RDONLY | nonblocking | (os.O_NOFOLLOW if nofollow else 0))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return _outcome("UNSUPPORTED", "EXPECTED_REGULAR_FILE")
            with open(fd, "rb", closefd=False) as stream:
                payload = stream.read(MAX_BYTES + 1)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return _outcome("UNKNOWN", "PUBLICATION_UNREADABLE")
    if len(payload) > MAX_BYTES:
        return _outcome("UNSUPPORTED", "PUBLICATION_BYTE_LIMIT")
    if hashlib.sha256(payload).hexdigest() != approval["analysisSha256"]:
        return _outcome("MISMATCH", "PUBLICATION_DIGEST_MISMATCH")
    try:
        body = _decode(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return _outcome("UNSUPPORTED", "INVALID_PUBLICATION_JSON")
    return _compare(body, approval, start_key, end_key, max_depth, max_paths, page)


class _Arguments(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default error includes arbitrary arguments such as local paths.
        print(json.dumps(_outcome("UNSUPPORTED", "INVALID_ARGUMENTS")))
        self.exit(2)


def main(argv):
    parser = _Arguments(prog="python3 -B -m jjamtong.tools.analysis_reuse call-paths", allow_abbrev=False,
                        description="Find ordered static JavaParser and WALA paths in one approved publication.")
    parser.add_argument("--analysis", action="append", help="one local jjamtong.methods.v1 publication")
    parser.add_argument("--approval", action="append", help="separately verified JSON object with analysisSha256, buildIdentity, "
                                           "scope, sourceTreeSha256 and configSha256")
    parser.add_argument("--from", dest="start", nargs="*", metavar="METHOD", help="module class name JVM-descriptor")
    parser.add_argument("--to", dest="end", nargs="*", metavar="METHOD", help="module class name JVM-descriptor")
    parser.add_argument("--max-depth", type=int, default=MAX_DEPTH)
    parser.add_argument("--max-paths", type=int, default=MAX_PATHS)
    args = parser.parse_args(argv)
    if len(args.analysis or []) > 1 or len(args.approval or []) > 1:
        parser.error("expected one publication and one approval")
    try:
        approval = None if args.approval is None else _decode(args.approval[0])
    except (ValueError, RecursionError):
        result = _outcome("UNSUPPORTED", "INVALID_READ_APPROVAL")
    else:
        result = call_paths(args.analysis[0] if args.analysis else None, approval, args.start, args.end,
                            args.max_depth, args.max_paths)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in {"FOUND", "NO_PATH", "PARTIAL"} else 2
