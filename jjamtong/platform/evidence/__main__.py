"""Local CLI; credentials come only from JJAMTONG_EVIDENCE_DSN."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re

from jjamtong.tools.method_evidence.evidence import BUILD_FIELDS, MAX_BYTES, build_identity, digest, read_otlp
from .contracts import (EvidenceReader, EvidenceTimeout, GraphRequest, SnapshotConflict,
                        SnapshotRef, VersionMismatch)
from .validation import validate_schema

_REPOSITORY_LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    publish = commands.add_parser("publish")
    publish.add_argument("--tenant", required=True)
    publish.add_argument("--index", type=Path, required=True)
    for name in ("graph", "trace"):
        sub = commands.add_parser(name)
        sub.add_argument("--tenant", required=True)
        sub.add_argument("--run-id", required=True)
        sub.add_argument("--index-sha256", required=True)
        if name == "graph":
            sub.add_argument("--analyzer", choices=("javaparser", "wala"), required=True)
            sub.add_argument("--root", nargs=4, metavar=("MODULE", "CLASS", "METHOD", "DESCRIPTOR"), required=True)
            sub.add_argument("--build-identity", nargs=5,
                             metavar=("REPOSITORY", "REVISION", "BUILD", "MODULE", "ARTIFACT_SHA256"),
                             help="Also require the exact five fields of the approved build")
            sub.add_argument("--depth", type=int, default=4)
            sub.add_argument("--nodes", type=int, default=200)
            sub.add_argument("--edges", type=int, default=500)
        else:
            sub.add_argument("--log", type=Path, required=True)
            sub.add_argument("--trace-id", required=True)
            sub.add_argument("--telemetry-config", required=True)
    args = parser.parse_args()
    dsn = os.environ.get("JJAMTONG_EVIDENCE_DSN")
    if not dsn:
        parser.error("JJAMTONG_EVIDENCE_DSN is required")
    try:
        import psycopg
    except ImportError:
        parser.error("Install the approved Psycopg dependencies before using the evidence store")
    from .postgres import IncompatibleSchema, PostgresEvidenceStore

    try:
        result = execute(args, PostgresEvidenceStore(dsn))
    except (IncompatibleSchema, SnapshotConflict, VersionMismatch) as exc:
        parser.error(str(exc))
    except EvidenceTimeout:
        parser.error("Evidence snapshot query time budget exceeded")
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        parser.error("Invalid evidence input or unsupported index fields")
    except psycopg.Error as exc:
        parser.error("Database operation failed: " + type(exc).__name__)
    except OSError:
        parser.error("Evidence input could not be read")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


def execute(args, store):
    if args.command == "init":
        store.initialize()
        result = {"schema": "jjamtong_evidence_v1", "initialized": True}
    elif args.command == "publish":
        with args.index.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Index exceeds 10 MiB")
        index = json.loads(raw)
        result = {"created": store.publish(args.tenant, index), "analysisRunId": index["analysisRunId"],
                  "indexSha256": index["indexSha256"]}
    else:
        ref = SnapshotRef(args.tenant, args.run_id, args.index_sha256)
        if args.command == "graph":
            request = GraphRequest(ref, args.analyzer, tuple(args.root), args.depth, args.nodes, args.edges)
            expected_build = None
            if args.build_identity:
                expected_build = build_identity(dict(zip(BUILD_FIELDS, args.build_identity)))
            try:
                result = _graph(store, request, expected_build)
            except EvidenceTimeout:
                result = _empty_graph("UNRESOLVED", "TIME_BUDGET")
        else:
            result = EvidenceReader(store, store).trace(ref, read_otlp(args.log), args.trace_id, args.telemetry_config)
    return result


def _empty_graph(status, reason):
    return {"status": status, "reasons": [reason], "methods": [], "calls": []}


def _graph(store, request, expected_build):
    with store.graph_snapshot(request.ref) as snapshot:
        index = snapshot.load(request.ref)
        if index is None:
            return _empty_graph("UNRESOLVED", "HISTORY_NOT_COLLECTED")
        validate_schema(index)
        identity = build_identity(index["buildIdentity"])
        if expected_build is not None and expected_build != identity:
            raise VersionMismatch("Stored build differs from the requested build identity")
        if identity["module"] != request.root[0]:
            return _empty_graph("UNSUPPORTED", "CROSS_MODULE_NOT_SUPPORTED")

        result = asdict(EvidenceReader(snapshot, snapshot).graph(request))
        # Older analyses may use a remote URL or other private repository identifier.
        # Keep the exact identity for comparison and expose a stable reference for display.
        repository = identity.pop("repository")
        identity["repositorySha256"] = digest(repository)
        if _REPOSITORY_LABEL.fullmatch(repository):
            identity["repository"] = repository
        result["provenance"] = {
            "tenant": request.ref.tenant,
            "buildIdentity": identity,
            "analyzer": {"name": request.analyzer, "version": index["staticEvidence"][request.analyzer]["version"]},
            "adapterVersion": index["provenance"]["adapterVersion"],
            "configSha256": index["configSha256"],
            "index": {"schema": index["schema"], "analysisRunId": index["analysisRunId"],
                      "indexSha256": index["indexSha256"]},
        }
        return result


if __name__ == "__main__":
    main()
