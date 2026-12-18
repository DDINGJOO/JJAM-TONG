"""Interpret analyzer-wide facts against one exact graph without rewriting its index."""
from collections import Counter, defaultdict
import json

from jjamtong.tools.method_evidence.evidence import method_key

MAX_DETAILS = 20
AGGREGATES = {"unresolved": "ANALYZER_UNRESOLVED", "excluded": "ANALYZER_EXCLUDED",
              "danglingCalls": "DANGLING_STATIC_CALLS"}
KINDS = {
    "native-body-unavailable": "BODY_UNAVAILABLE",
    "no-body-declaration": "BODY_UNAVAILABLE",
    "call-resolution-failed": "CALL_RESOLUTION_FAILED",
    "constructor-resolution-failed": "CALL_RESOLUTION_FAILED",
    "no-included-CHA-target": "CALL_RESOLUTION_FAILED",
    "declaration-resolution-failed": "DECLARATION_RESOLUTION_FAILED",
    "reflection-target-not-inferred": "UNSUPPORTED",
    "method-reference-not-expanded": "UNSUPPORTED",
    "lambda-body-not-attributed-to-enclosing-method": "UNSUPPORTED",
}


def coverage_counts(tool, inventory_size, dangling):
    return {"inventoryMethods": inventory_size, "inputCalls": len(tool["calls"]),
            "indexedCalls": len(tool["calls"]) - dangling, "danglingCalls": dangling,
            "unresolved": len(tool.get("unresolved", [])), "excluded": len(tool.get("excluded", []))}


def _matches_projection(result, selected, outgoing):
    """Replay reachable calls, including duplicates, up to the projection depth."""
    request = result.request
    if (len(selected) != len(result.methods) or len(selected) > request.max_nodes
            or len(result.calls) > request.max_edges):
        return False
    remaining = Counter(json.dumps(call, sort_keys=True) for call in result.calls)
    reached = frontier = {request.root}
    for depth in range(request.max_depth + 1):
        following = set()
        for caller in frontier:
            for target, call in outgoing[caller]:
                if target not in selected:
                    return False
                if depth == request.max_depth:
                    # Storage checks for new nodes here without emitting back edges.
                    if target not in reached:
                        return False
                    continue
                key = json.dumps(call, sort_keys=True)
                if not remaining[key]:
                    return False
                remaining[key] -= 1
                following.add(target)
        frontier = following - reached
        if not frontier:
            break
        reached.update(frontier)
    return reached == selected and not any(remaining.values())


def graph_diagnostics(tool, result):
    """Only an exact diagnostic owner, never a target or source line, establishes scope."""
    selected = {tuple(key) for key in result.methods}
    methods, declarations, duplicates = set(), set(), set()
    for definition in tool["methods"]:
        key = method_key(definition)
        if key in methods:
            duplicates.add(key)
        methods.add(key)
        if (definition.get("abstract") is True and definition.get("hasBody") is False
                and definition.get("native") is False):
            declarations.add(key)
    declarations.difference_update(duplicates)

    reasons = set(result.reasons).difference(AGGREGATES.values())
    if (result.request.root not in selected or not selected <= methods
            or (result.status == "PARTIAL" and not result.reasons)):
        reasons.add("GRAPH_INCOMPLETE")
    if "unresolved" not in tool or "excluded" not in tool:
        reasons.add("DIAGNOSTICS_NOT_COLLECTED")
    dangling, outgoing = [], defaultdict(list)
    for call in tool["calls"]:
        caller, target = method_key(call["caller"]), method_key(call["target"])
        if caller not in methods or target not in methods:
            dangling.append(call)
        elif caller in selected:
            outgoing[caller].append((target, call))
    counts = coverage_counts(tool, len(methods), len(dangling))
    if result.coverage.get("analyzerVersion") != tool["version"]:
        reasons.add("GRAPH_INCOMPLETE")
    for field, count in counts.items():
        claimed = result.coverage.get(field)
        if type(claimed) is not int or claimed != count or (not count and AGGREGATES.get(field) in result.reasons):
            reasons.add("DIAGNOSTIC_COUNT_MISMATCH")
    if not reasons and not _matches_projection(result, selected, outgoing):
        reasons.add("GRAPH_INCOMPLETE")
    complete = not reasons
    buckets = {"selected": [], "unknown": [], "outside": [], "normalDeclarations": []}
    summary = dict.fromkeys(buckets, 0)

    def add(key, target, kind, field):
        if key not in methods or key in duplicates:
            scope = "unknown"
        elif key in selected:
            scope = "selected"
        else:
            scope = "outside" if complete else "unknown"
        bucket = "normalDeclarations" if kind == "NORMAL_DECLARATION" else scope
        summary[bucket] += 1
        if bucket in ("selected", "unknown"):
            reasons.add(AGGREGATES[field])
        if len(buckets[bucket]) < MAX_DETAILS:
            target_key = method_key(target) if target and target["module"] == result.request.root[0] else None
            buckets[bucket].append({"kind": kind, "scope": scope,
                                    "method": list(key) if key in methods else None,
                                    "target": list(target_key) if target_key else None})

    for field in ("unresolved", "excluded"):
        for item in tool.get(field, []):
            owner = item.get("caller", item.get("method"))
            key = method_key(owner) if owner else None
            if "caller" in item and "method" in item:
                key = None
            # Older producers counted abstract declarations as unresolved.
            # Keep the raw count while showing each declaration once below.
            if (field == "unresolved" and item["reason"] == "no-body-declaration"
                    and "method" in item and "target" not in item and key in declarations):
                continue
            kind = "EXCLUDED" if field == "excluded" else KINDS.get(item["reason"], "UNCLASSIFIED")
            add(key, item.get("target"), kind, field)

    for call in dangling:
        add(method_key(call["caller"]), call["target"], "DANGLING_CALL", "danglingCalls")
    for key in sorted(declarations):
        add(key, None, "NORMAL_DECLARATION", None)

    details = [item for group in buckets.values() for item in group][:MAX_DETAILS]
    return {**summary, "policy": "jjamtong.graph-diagnostics.v1",
            "truncated": sum(summary.values()) > len(details), "items": details}, sorted(reasons)
