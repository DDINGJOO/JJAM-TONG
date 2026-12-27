"""Bounded, analyzer-local simple cycles rooted at an approved JVM method."""
from collections import Counter, defaultdict, deque
import hashlib
import json
import os
import stat

from jjamtong.tools.analysis_reuse import call_paths as paths
from jjamtong.tools.analysis_reuse.publication import has_graph_inventory
from . import call_target_delta as delta
from .evidence import HEX64, IDENTIFIER, MAX_BYTES, validate_index

MAX_ROWS = 50_000
MAX_REPORT = 128 * 1024
PINS = ("analysisRunId", "configSha256", "indexSha256", "fileSha256")


def _reject(status, reason):
    return dict(status=status, reason=reason, observation="NOT_COLLECTED")


def _search(graph, start, reasons):
    queue: deque[tuple] = deque([(start,)])
    cycles = []
    visits = 0
    remaining = MAX_REPORT
    while queue:
        route = queue.popleft()
        for target in graph.neighbors.get(route[-1], ()):
            visits += 1
            if visits > paths.MAX_EDGE_VISITS:
                reasons.add("SEARCH_LIMIT")
                return cycles
            if target == start:
                methods = route + (start,)
                cycle = dict(methods=[dict(zip(paths.METHOD_FIELDS, key)) for key in methods],
                             edges=[dict(kind=graph.edges[a][b]) for a, b in zip(route, methods[1:])])
                remaining -= len(json.dumps(cycle))
                if remaining < 0 or len(cycles) == paths.MAX_PATHS:
                    reasons.add("OUTPUT_LIMIT")
                    return cycles
                cycles.append(cycle)
            elif target not in route:
                if len(route) >= paths.MAX_DEPTH:
                    reasons.add("DEPTH_LIMIT")
                else:
                    queue.append(route + (target,))
    return cycles


def _analyze(name, tool, start, policy, inventory) -> dict:
    declarations = defaultdict(list)
    for row in tool["methods"]:
        key = delta._endpoint(row)
        if key is not None:
            declarations[key].append(row)
    if name == "wala" and not delta._wala_entrypoints_known(policy, declarations, inventory):
        raise ValueError("unverified roots")

    def allowed(key):
        if (key[0] != start[0] or not delta._includes_class(key[1], policy["includePackage"],
                                                          policy["excludedPackages"])):
            return False
        method = delta._unique_declaration(key, declarations, inventory)
        return method is not None and delta._wala_declaration_kind(method) == "concrete"

    graph = paths._graph(tool, name, allowed)
    reasons = graph.reasons
    if not isinstance(tool.get("excluded"), list):
        reasons.add("EXCLUSIONS_UNKNOWN")
    if start not in graph.declarations or (graph.reachability is not None and
                                           graph.reachability.get(start) is not True):
        return dict(version=tool["version"], status="UNKNOWN", cycles=[], reasons=["METHOD_UNAVAILABLE"])
    cycles = _search(graph, start, reasons)
    status = "PARTIAL" if reasons else "FOUND" if cycles else "NO_CYCLE"
    return dict(version=tool["version"], status=status, cycles=cycles, reasons=sorted(reasons))


def _query(data, approval, start):
    if hashlib.sha256(data).hexdigest() != approval["fileSha256"]:
        return _reject("MISMATCH", "FILE_MISMATCH")
    index = paths._decode(data.decode())
    if index.get("schema") != "jjamtong.method-index.v1":
        return _reject("UNSUPPORTED", "INDEX_SCHEMA")
    if any(index.get(k) != approval[k] for k in (*PINS[:-1], "buildIdentity")):
        return _reject("MISMATCH", "INDEX_MISMATCH")
    validate_index(index)
    config = index["config"]
    if not config.get("schema") or not config.get("adapter"):
        return _reject("UNKNOWN", "ANALYSIS_FORMAT_MISSING")
    if config.get("schema") != paths.SCHEMA or config.get("adapter") != "0.2.4":
        return _reject("UNSUPPORTED", "ANALYSIS_FORMAT")
    tools = index.get("staticEvidence", {})
    for name in paths.EDGE_KINDS:
        tool = tools.get(name)
        if not tool or not has_graph_inventory(tool):
            return _reject("UNKNOWN", "MISSING_ANALYZER")
        if any(len(tool.get(k, [])) > MAX_ROWS for k in paths.COLLECTIONS):
            return _reject("PARTIAL", "INPUT_LIMIT")
    if len(index["methods"]) > MAX_ROWS:
        return _reject("PARTIAL", "INPUT_LIMIT")
    inputs = index.get("input", {})
    if (inputs.get("artifactSha256") != approval["buildIdentity"]["artifactSha256"]
            or not all(HEX64.fullmatch(inputs.get(k, "")) for k in ("sourceTreeSha256", "classInputSha256"))):
        return _reject("UNKNOWN", "INPUT_UNVERIFIED")
    policy = delta._wala_policy(index, tools["wala"], start[0], "selected")
    scope = policy["includePackage"], policy["excludedPackages"]
    if not scope[0] or not policy["exclusionsComplete"] or not delta._includes_class(start[1], *scope):
        return _reject("UNKNOWN", "SCOPE_UNAVAILABLE")
    if not delta._comparison_config_sha(index, index, policy, policy, scope):
        return _reject("UNKNOWN", "SETTINGS_UNVERIFIED")
    if policy["dependencyArtifactsIncomplete"]:
        return _reject("UNKNOWN", "DEPENDENCIES_UNVERIFIED")
    inventory = Counter(delta._endpoint(row) for row in index["methods"])
    if None in inventory or inventory[start] != 1:
        return _reject("UNKNOWN", "INVALID_INVENTORY")
    results = {name: _analyze(name, tools[name], start, policy, inventory) for name in paths.EDGE_KINDS}
    states = {result["status"] for result in results.values()}
    if states == {"UNKNOWN"}:
        return _reject("UNKNOWN", "METHOD_UNAVAILABLE")
    status = "PARTIAL" if states & {"PARTIAL", "UNKNOWN"} else "FOUND" if "FOUND" in states else "NO_CYCLE"
    return dict(status=status, analyzers=results, observation="NOT_COLLECTED",
                provenance={k: approval[k] for k in PINS})


def query(path, pinned, method):
    unavailable = _reject("UNKNOWN", "READ_UNAVAILABLE")
    try:
        approval = paths._decode(pinned)
        if (set(approval) != {*PINS, "buildIdentity"} or not IDENTIFIER.fullmatch(approval["analysisRunId"])
                or not all(HEX64.fullmatch(approval[k]) for k in PINS[1:])
                or paths._identity(approval["buildIdentity"]) != approval["buildIdentity"]):
            return unavailable
        start = paths._key(method)
        if (not start or start[0] != approval["buildIdentity"]["module"]
                or delta._endpoint(dict(zip(paths.METHOD_FIELDS, start))) != start):
            return unavailable
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode) or not before.st_mode & 0o444 or not os.access(path, os.R_OK):
            return unavailable
        with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                return unavailable
            data = stream.read(MAX_BYTES + 1)
            result = (_reject("PARTIAL", "INPUT_LIMIT") if len(data) > MAX_BYTES
                      else _query(data, approval, start))
            after = os.lstat(path)
            if (not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns
                    or not os.access(path, os.R_OK)):
                return unavailable
            return result
    except (OSError, AttributeError, TypeError, KeyError, ValueError, RecursionError, OverflowError):
        return unavailable


def run(path, approval, method):
    result = query(path, approval, method)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("FOUND", "PARTIAL", "NO_CYCLE") else 2
