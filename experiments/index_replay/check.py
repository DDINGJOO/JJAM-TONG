"""Replay synthetic method indexes through the existing diagnostic reader, without a DB."""
import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

from jjamtong.tools.method_evidence.evidence import build_identity
from jjamtong.platform.evidence.contracts import (
    EvidenceReader, GraphRequest, GraphResult, SnapshotRef, VersionMismatch, prepare,
    symbol, symbol_json,
)


class Replay:
    def __init__(self, indexes):
        self._runs = {}
        for index in deepcopy(list(indexes)):
            projections = prepare(index)
            run = index["analysisRunId"]
            if run in self._runs:
                raise ValueError("Duplicate analysis run")
            self._runs[run] = index, projections
        self._reader = EvidenceReader(self, self)

    def graph(self, request):
        return self._reader.graph(request)

    def load(self, ref):
        if ref.tenant != "synthetic" or ref.run_id not in self._runs:
            return None
        return self._runs[ref.run_id][0]

    def walk(self, request):
        index = self.load(request.ref)
        if index is None or index["indexSha256"] != request.ref.index_sha256:
            raise VersionMismatch("Projection does not match the selected run")
        data = self._runs[request.ref.run_id][1][request.analyzer]
        root = symbol_json(request.root)
        if root not in data["nodes"]:
            return GraphResult(request, "UNRESOLVED", [], [], ["ROOT_NOT_FOUND"], {})
        seen = {root}
        frontier = {root}
        calls = []
        reasons = set()
        for depth in range(request.max_depth + 1):
            following = set()
            for _, caller, target, call in data["edges"]:
                if caller not in frontier:
                    continue
                if depth == request.max_depth:
                    if target not in seen:
                        reasons.add("DEPTH_LIMIT")
                    continue
                if len(calls) >= request.max_edges:
                    reasons.add("EDGE_LIMIT")
                    break
                if target not in seen:
                    if len(seen) >= request.max_nodes:
                        reasons.add("NODE_LIMIT")
                        continue
                    following.add(target)
                    seen.add(target)
                calls.append(call)
            frontier = following
            if not frontier:
                break
        return GraphResult(request, "PARTIAL" if reasons else "STATIC_CANDIDATES",
                           [json.loads(key) for key in sorted(seen)], deepcopy(calls),
                           sorted(reasons), dict(data["coverage"]))


def verify_path(tool, result):
    """Compute transitive closure from raw calls independently of the projected rows."""
    methods = {symbol(m): m for m in tool["methods"]}
    if len(methods) != len(tool["methods"]) or not methods:
        raise ValueError("Need a nonempty, unambiguous method inventory")
    reached = {result.request.root}
    while True:
        targets = {symbol(c["target"]) for c in tool["calls"] if symbol(c["caller"]) in reached}
        added = (targets & methods.keys()) - reached
        if not added:
            break
        reached.update(added)
    expected = [c for c in tool["calls"] if symbol(c["caller"]) in reached
                and symbol(c["target"]) in methods]

    def counts(calls):
        return Counter(json.dumps(c, sort_keys=True) for c in calls)

    if (Counter(map(tuple, result.methods)) != Counter(reached)
            or counts(result.calls) != counts(expected)):
        raise ValueError("Selected path differs from the source or exceeds the replay budget")
    normal = {key for key, m in methods.items() if m.get("abstract") is True
              and m.get("native") is False and m.get("hasBody") is False}
    diagnostics = result.diagnostics
    if not diagnostics or diagnostics["normalDeclarations"] != len(normal):
        raise ValueError("Declaration count differs from source")
    if diagnostics["unknown"]:
        raise ValueError("Unknown diagnostic scope")
    shown = {(tuple(item["method"]), item["scope"]) for item in diagnostics["items"]
             if item["kind"] == "NORMAL_DECLARATION"}
    scopes = {(key, "selected" if key in reached else "outside") for key in normal}
    if not shown <= scopes or (not diagnostics["truncated"] and shown != scopes):
        raise ValueError("Declaration scope differs from source")
    owners = [symbol(c["caller"]) for c in tool["calls"] if symbol(c["target"]) not in methods]
    for field in ("unresolved", "excluded"):
        if field not in tool:
            raise ValueError("Missing diagnostic inventory")
        for item in tool[field]:
            owner = symbol(item.get("caller") or item.get("method"))
            if (field == "unresolved" and item["reason"] == "no-body-declaration"
                    and "method" in item and "target" not in item and owner in normal):
                continue
            owners.append(owner)
    selected = sum(owner in reached for owner in owners)
    if (diagnostics["selected"] != selected
            or diagnostics["outside"] != len(owners) - selected
            or result.status != ("PARTIAL" if selected else "STATIC_CANDIDATES")):
        raise ValueError("Selected diagnostic impact differs from source")


def check(indexes):
    indexes = list(indexes)
    replay = Replay(indexes)
    refs = [SnapshotRef("synthetic", i["analysisRunId"], i["indexSha256"]) for i in indexes]
    builds = Counter(json.dumps(build_identity(i["buildIdentity"]), sort_keys=True) for i in indexes)
    if len(builds) < 2 or min(builds.values()) < 2:
        raise ValueError("Need at least two builds with two analyses each")
    for index, ref in zip(indexes, refs):
        for analyzer, tool in index["staticEvidence"].items():
            statuses = Counter()
            if not tool["methods"]:
                raise ValueError("Missing analyzer inventory")
            for method in tool["methods"]:
                request = GraphRequest(ref, analyzer, symbol(method), max_depth=12,
                                       max_nodes=5000, max_edges=10000)
                result = replay.graph(request)
                verify_path(tool, result)
                statuses[result.status] += 1
            for other in refs:
                if other == ref:
                    continue
                wrong = replace(ref, index_sha256=other.index_sha256)
                try:
                    replay.graph(replace(request, ref=wrong))
                except VersionMismatch:
                    continue
                raise ValueError("Crossed digest was accepted")
            yield dict(run=ref.run_id, digest=ref.index_sha256, analyzer=analyzer,
                       version=tool["version"], statuses=dict(statuses),
                       normal=result.diagnostics["normalDeclarations"], rejected=len(refs) - 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indexes", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps(list(check(json.loads(p.read_bytes()) for p in args.indexes))))
