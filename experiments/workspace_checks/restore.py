"""Compare an independent pg_restore target with the source at dump time."""
from dataclasses import asdict
import json
from time import perf_counter
from uuid import uuid4

from jjamtong.platform.evidence.contracts import SnapshotRef, prepare
from jjamtong.platform.evidence.postgres import PREFIX


def _ref(tenant, index):
    return SnapshotRef(tenant, index["analysisRunId"], index["indexSha256"])


def _evidence(lab, indices):
    """Capture whole SQL projections, plus one non-empty HTTP graph per analyzer."""
    with lab.connect() as db:
        methods = db.execute(
            "SELECT run_id,analyzer,symbol FROM " + PREFIX +
            "method WHERE tenant_id=%s ORDER BY run_id,analyzer,symbol", (lab.tenant,)).fetchall()
        calls = db.execute(
            "SELECT run_id,analyzer,ordinal,caller,target,evidence FROM " + PREFIX +
            "call WHERE tenant_id=%s ORDER BY run_id,analyzer,ordinal", (lab.tenant,)).fetchall()
    graphs = []
    first, second = indices
    for index, other in ((first, second), (second, first)):
        ref = _ref(lab.tenant, index)
        if lab.store.load(ref) != index:
            raise AssertionError("Stored analysis differs from input")
        query = {"run_id": ref.run_id, "index_sha256": ref.index_sha256}
        code, snapshot = lab.get("/api/snapshot", query)
        if (code != 200 or snapshot["ref"] != asdict(ref)
                or snapshot["buildIdentity"] != index["buildIdentity"]):
            raise AssertionError("Snapshot API returned a different build")
        code, error = lab.get("/api/snapshot", dict(query, index_sha256=other["indexSha256"]))
        if code != 409 or error.get("error") != "VERSION_MISMATCH":
            raise AssertionError("Snapshot API did not report a crossed analysis hash")
        for analyzer, projection in sorted(prepare(index).items()):
            if not projection["edges"]:
                raise ValueError("Restore check requires an indexed call for each analyzer")
            root = json.loads(projection["edges"][0][1])
            params = dict(zip(("module", "class", "name", "descriptor"), root))
            code, graph = lab.get("/api/graph", dict(query, analyzer=analyzer, **params))
            if (code != 200 or graph["request"]["ref"] != asdict(ref)
                    or graph["request"]["analyzer"] != analyzer or graph["request"]["root"] != root
                    or graph["status"] not in ("STATIC_CANDIDATES", "PARTIAL")
                    or not graph["calls"] or "TIME_BUDGET" in graph["reasons"]):
                raise AssertionError("Missing or mismatched pinned graph")
            graphs.append(graph)
    return methods, calls, graphs


def run(lab):
    indices = lab.indices
    if (len(indices) != 2 or indices[0]["buildIdentity"] == indices[1]["buildIdentity"]
            or indices[0]["analysisRunId"] == indices[1]["analysisRunId"]):
        raise ValueError("Two distinct builds required for recovery comparison")
    original = _evidence(lab, indices)
    # Same documents, distinct tenant. Re-seeding only the two fixture rows cannot pass.
    marker = "checkpoint-" + uuid4().hex
    first, late = indices
    if not lab.store.publish(marker, first):
        raise AssertionError("Pre-backup marker already present")
    start = perf_counter()
    archive = lab.dump()
    dumped = perf_counter()
    if not archive or not lab.store.publish(marker, late):
        raise AssertionError("Missing archive or post-backup marker")
    restore_start = perf_counter()
    with lab.restored(archive) as target:
        ready = perf_counter()
        if target.store.load(_ref(marker, first)) != first:
            raise AssertionError("Restored store lacks the pre-backup marker")
        if target.store.load(_ref(marker, late)) is not None:
            raise AssertionError("Restore included a post-backup record")
        if _evidence(target, indices) != original:
            raise AssertionError("Restored projection or graph differs from the source")
        verified = perf_counter()
    if lab.store.load(_ref(marker, late)) != late:
        raise AssertionError("Source lost its post-backup record")
    methods, calls, graphs = original
    return {"dumpBytes": len(archive), "dumpMs": round((dumped - start) * 1000, 1),
            "restoreToReadyMs": round((ready - restore_start) * 1000, 1),
            "restoreToVerifiedMs": round((verified - restore_start) * 1000, 1),
            "snapshots": len(indices), "methodRows": len(methods), "callRows": len(calls),
            "pinnedGraphs": len(graphs), "crossedHashesRejected": len(indices),
            "preBackupMarkerRestored": True, "postBackupMarkerSourceOnly": True}
