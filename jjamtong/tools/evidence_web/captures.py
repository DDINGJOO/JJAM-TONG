"""Bounded local import of method indices and recorded HTTP request evidence."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from jjamtong.tools.method_evidence.evidence import HEX64, MAX_BYTES, build_identity, read_otlp, valid_id
from .preview_store import SnapshotStore

TENANT = "local-captures"


def load_workspace(workspace_type, index_files, captures, telemetry_config=None):
    """Use only the named trace in each paired report and logging-OTLP file."""
    remaining = MAX_BYTES

    def read(path):
        nonlocal remaining
        path = Path(path)
        if not path.is_file():
            raise ValueError("Expected a local evidence file")
        with path.open("rb") as stream:
            data = stream.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("Evidence files exceed the combined 10 MiB budget")
        return data

    indices = [json.loads(read(path)) for path in index_files]
    store = SnapshotStore(TENANT, indices)
    by_run = {index["analysisRunId"]: index for index in indices}
    if len(by_run) != len(indices):
        raise ValueError("Supply each analysis run once")
    if telemetry_config is not None and (not isinstance(telemetry_config, str) or not HEX64.fullmatch(telemetry_config)):
        raise ValueError("Invalid telemetry configuration digest")
    config = telemetry_config
    spans, selected = [], {}
    for report_path, log_path in captures:
        report = json.loads(read(report_path))
        raw = read(log_path)
        index = by_run.get(report["analysisRunId"])
        if (report.get("schema") != "jjamtong.boot-evidence-smoke.v1" or index is None
                or report.get("runtimeArtifactVerified") is not True
                or report["indexSha256"] != index["indexSha256"]
                or report["buildIdentity"] != index["buildIdentity"]
                or report["rawLogSha256"] != sha256(raw).hexdigest()
                or report["rawLogBytes"] != len(raw)):
            raise ValueError("Capture report does not match the supplied index and log")
        telemetry = report["telemetryConfigSha256"]
        if not HEX64.fullmatch(telemetry) or config not in (None, telemetry):
            raise ValueError("Expected a single telemetry configuration")
        config = telemetry
        trace_id = report["trace"]["traceId"]
        if not valid_id(trace_id, 32) or trace_id in selected:
            raise ValueError("Expected a distinct trace in each report")
        parsed = read_otlp(raw)
        if parsed["collectionReasons"]:
            raise ValueError("Incomplete log input cannot be attributed to a single request")
        selected[trace_id] = index
        spans.extend(s for s in parsed["spans"] if s["traceId"] == trace_id)

    collection = {"spans": spans, "collectionReasons": []} if selected else None
    workspace = workspace_type(store, TENANT, catalog=store, collection=collection, telemetry_config=config)
    # Recompute the join. Never trust the trace verdict or spans embedded in a report.
    for trace_id, index in selected.items():
        result = workspace.trace(dict(trace_id=trace_id, run_id=index["analysisRunId"],
                                      index_sha256=index["indexSha256"]))
        if result["status"] not in ("OBSERVED", "PARTIAL") or not result.get("spans"):
            raise ValueError("No matching request spans for the recorded build")
    workspace.build_keys = {run: tuple(sorted(build_identity(i["buildIdentity"]).items()))
                            for run, i in by_run.items()}
    workspace.build_info = {
        "builds": len(set(workspace.build_keys.values())),
        "snapshots": len(indices),
        "modules": sorted({i["buildIdentity"]["module"] for i in indices}),
    }
    workspace.update_counts()
    return workspace


def count_traces(workspace):
    spans = (workspace.collection or {}).get("spans", [])
    config = workspace.telemetry_config
    # A build can be analyzed more than once. Count each trace once per
    # matching artifact, including a second module present in the same trace.
    by_build = defaultdict(set)
    for span in spans:
        resource = span["resource"]
        if resource.get("configSha256") != config:
            continue
        try:
            identity = build_identity(resource)
        except ValueError:
            continue  # No build attribution. The trace still carries its rejection reason.
        by_build[tuple(sorted(identity.items()))].add(span["traceId"])
    workspace.capture_counts = {run: len(by_build[key]) for run, key in workspace.build_keys.items()}
    workspace.build_info = dict(workspace.build_info, traces=len({s["traceId"] for s in spans}))
