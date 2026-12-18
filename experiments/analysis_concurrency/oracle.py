"""Check complete HTTP graphs against the original synthetic analysis, never a prior response."""
from dataclasses import asdict

from experiments.index_replay.check import verify_path
from jjamtong.platform.evidence.contracts import GraphRequest, GraphResult, SnapshotRef, symbol
from jjamtong.platform.evidence.diagnostics import KINDS


def verify(index, analyzer, root, tenant, status, data):
    ref = SnapshotRef(tenant, index["analysisRunId"], index["indexSha256"])
    request = GraphRequest(ref, analyzer, root, 12, 80, 200)
    expected = dict(asdict(request), root=list(root))
    if status != 200 or not isinstance(data, dict) or data.get("request") != expected:
        raise ValueError("Wrong HTTP status, analysis identity or graph selection")

    tool = index["staticEvidence"][analyzer]
    result = GraphResult(**dict(data, request=request))
    inventory = {symbol(m) for m in tool["methods"]}
    dangling = [call for call in tool["calls"] if symbol(call["target"]) not in inventory]
    coverage = dict(inventoryMethods=len(inventory), analyzerVersion=tool["version"],
                    inputCalls=len(tool["calls"]), indexedCalls=len(tool["calls"]) - len(dangling),
                    danglingCalls=len(dangling), unresolved=len(tool["unresolved"]),
                    excluded=len(tool["excluded"]))
    if result.coverage != coverage:
        raise ValueError("Analyzer coverage differs from source")
    if root not in inventory:
        if result != GraphResult(request, "UNRESOLVED", [], [], ["ROOT_NOT_IN_ANALYZER"], coverage):
            raise ValueError("Expected an absent root without a substitute graph")
        return
    verify_path(tool, result)
    diagnostics = result.diagnostics
    if diagnostics["policy"] != "jjamtong.graph-diagnostics.v1":
        raise ValueError("Need v1 diagnostic details")
    reached = set(map(tuple, result.methods))
    normal = {symbol(m) for m in tool["methods"] if m.get("abstract") is True
              and m.get("hasBody") is False and m.get("native") is False}
    details = []
    reasons = set()

    def add(owner, target, kind, reason):
        scope = "selected" if owner in reached else "outside"
        shown = symbol(target) if target and target["module"] == root[0] else None
        details.append((owner, shown, kind, scope))
        if reason and owner in reached:
            reasons.add(reason)

    for owner in sorted(normal):
        add(owner, None, "NORMAL_DECLARATION", None)
    for field in ("unresolved", "excluded"):
        for item in tool[field]:
            owner = symbol(item.get("caller") or item["method"])
            if (field == "unresolved" and item["reason"] == "no-body-declaration"
                    and "method" in item and "target" not in item and owner in normal):
                continue
            kind = "EXCLUDED" if field == "excluded" else KINDS.get(item["reason"], "UNCLASSIFIED")
            add(owner, item.get("target"), kind, "ANALYZER_" + field.upper())
    for call in dangling:
        add(symbol(call["caller"]), call["target"], "DANGLING_CALL", "DANGLING_STATIC_CALLS")
    # v1 shows selected issues first, then outside issues, then normal declarations.
    details.sort(key=lambda row: (row[2] == "NORMAL_DECLARATION",
                                  row[2] != "NORMAL_DECLARATION" and row[3] == "outside"))
    actual = [(tuple(d["method"]), tuple(d["target"]) if d["target"] else None,
               d["kind"], d["scope"]) for d in diagnostics["items"]]
    if (actual != details[:20] or diagnostics["truncated"] != (len(details) > 20)
            or result.reasons != sorted(reasons)):
        raise ValueError("Diagnostic details or reasons differ from source")
