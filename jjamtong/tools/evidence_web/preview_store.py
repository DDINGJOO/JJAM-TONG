"""Read-only adapter for small, validated snapshots supplied at startup."""
from copy import deepcopy
import json

from jjamtong.platform.evidence.contracts import (GraphResult, SnapshotConflict, SnapshotRef,
                                            VersionMismatch, identifier, prepare, symbol_json)
from jjamtong.platform.evidence.diagnostics import AGGREGATES
from .service import metadata


class SnapshotStore:
    def __init__(self, tenant, indices):
        self._tenant = identifier(tenant)
        self._runs = {}
        for source in indices:
            index = deepcopy(source)
            derived = prepare(index)
            run = index["analysisRunId"]
            if run in self._runs and self._runs[run][0]["indexSha256"] != index["indexSha256"]:
                raise SnapshotConflict("Analysis run already exists with different content")
            for rows in derived.values():
                # Match the SQL traversal order, retaining distinct repeated call sites.
                rows["edges"].sort(key=lambda edge: (edge[1], edge[2], edge[0]))
            self._runs[run] = index, derived

    def snapshots(self, tenant, limit, offset):
        runs = sorted(self._runs, reverse=True) if tenant == self._tenant else []
        snapshots = []
        for run in runs[offset:offset + limit]:
            index, derived = self._runs[run]
            ref = SnapshotRef(tenant, run, index["indexSha256"])
            coverage = {key: rows["coverage"] for key, rows in derived.items()}
            snapshots.append(metadata(ref, index["buildIdentity"], index["schema"],
                                      index["configSha256"], coverage))
        return {"snapshots": snapshots, "hasMore": len(runs) > offset + limit, "offset": offset,
                "limit": limit, "order": "run-id-desc"}

    def _select(self, ref):
        selected = self._runs.get(ref.run_id) if ref.tenant == self._tenant else None
        if selected is not None and selected[0]["indexSha256"] != ref.index_sha256:
            raise VersionMismatch("Requested digest differs from the loaded snapshot")
        return selected

    def load(self, ref):
        selected = self._select(ref)
        return deepcopy(selected[0]) if selected is not None else None

    def walk(self, request):
        selected = self._select(request.ref)
        if selected is None:
            return GraphResult(request, "UNRESOLVED", [], [], ["HISTORY_NOT_COLLECTED"], {})
        rows = selected[1][request.analyzer]
        coverage = rows["coverage"].copy()
        root = symbol_json(request.root)
        if root not in rows["nodes"]:
            return GraphResult(request, "UNRESOLVED", [], [], ["ROOT_NOT_IN_ANALYZER"], coverage)

        visited, frontier, calls, reasons = {root}, {root}, [], set()
        for depth in range(request.max_depth + 1):
            following = set()
            for _, caller, target, evidence in rows["edges"]:
                if caller not in frontier:
                    continue
                if depth == request.max_depth:
                    if target not in visited:
                        reasons.add("DEPTH_LIMIT")
                        break
                    continue
                if len(calls) >= request.max_edges:
                    reasons.add("EDGE_LIMIT")
                    break
                if target not in visited:
                    if len(visited) >= request.max_nodes:
                        reasons.add("NODE_LIMIT")
                        break
                    visited.add(target)
                    following.add(target)
                calls.append(deepcopy(evidence))
            if reasons or not following:
                break
            frontier = following
        reasons.update(reason for field, reason in AGGREGATES.items() if coverage[field])
        return GraphResult(request, "PARTIAL" if reasons else "STATIC_CANDIDATES",
                           [json.loads(node) for node in sorted(visited)], calls, sorted(reasons), coverage)


# Preserve the existing preview import.
PreviewStore = SnapshotStore
