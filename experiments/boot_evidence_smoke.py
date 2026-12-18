"""Run one actual Boot POST in an isolated MSA project, then query exact-build DB evidence."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import time
import uuid

from experiments.execution_agent_smoke import (AGENT_SHA, BUILD_KEYS, active_containers,
                                               command, digest, file_digest, properties,
                                               request, wait_for)
from jjamtong.platform.evidence.contracts import EvidenceReader, GraphRequest, SnapshotRef, VersionMismatch
from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
from jjamtong.tools.method_evidence.evidence import read_otlp, validate_index

PROJECT = "jjamtong-boot-evidence"
METHODS = ("io.jjamtong.sandbox.board.BoardController[create];"
           "io.jjamtong.sandbox.board.PostWriteService[create,normalizeTitle,validate,appendEvent]")


def isolate(model, build, *, cached):
    """Scope the trusted Playground Compose fixture to this invocation."""
    project = PROJECT + "-" + uuid.uuid4().hex
    model["name"] = project
    for section in ("volumes", "networks"):
        for name, item in model[section].items():
            if item.get("external") or item.get("driver_opts"):
                raise ValueError("Shared Compose resources cannot be used by the smoke test")
            item["name"] = project + "_" + name
    for name, svc in model["services"].items():
        if svc.get("container_name") or svc.get("network_mode"):
            raise ValueError("The smoke test needs project-scoped containers and networks")
        if name not in ("board-api", "activity-worker"):
            if svc.get("ports"):
                raise ValueError("Unexpected exposed infrastructure port")
            continue
        svc["ports"] = [{"target": 8080, "host_ip": "127.0.0.1", "protocol": "tcp"}]
        if cached:
            svc.pop("build", None)
            svc["image"] = f"{PROJECT}/{name}:{build}"
        else:
            svc["build"]["args"]["BUILD_ID"] = build
            # Compose names the image from the unique project and removes it with --rmi local.
            svc.pop("image", None)


def temporary_store(model):
    """Use a private, independently disposable evidence DB, separate from the app's DB."""
    if "evidence-store" in model["services"]:
        raise ValueError("Reserved smoke service name is in use")
    password = uuid.uuid4().hex
    model["services"]["evidence-store"] = {
        "image": "postgres:17.11", "pull_policy": "never",
        "environment": {"POSTGRES_USER": "evidence", "POSTGRES_DB": "evidence",
                        "POSTGRES_PASSWORD": password},
        "ports": [{"target": 5432, "host_ip": "127.0.0.1", "protocol": "tcp"}],
        "mem_limit": "512m", "cpus": 1,
    }
    return password


def local_port(compose, module, target=8080):
    binding = command(compose + ["port", module, str(target)]).stdout.strip()
    host, _, port = binding.partition(":")
    if host != "127.0.0.1" or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("Expected one loopback port for the smoke service")
    return int(port)


def check_runtime(runtime, expected):
    if (runtime.get("build") != {key: expected[key] for key in BUILD_KEYS}
            or runtime.get("artifactDigestVerified") is not True):
        raise AssertionError("Runtime build or deployment digest differs from the expected artifact")


def project_resources(project):
    label = "label=com.docker.compose.project=" + project
    return any(command(["docker", *args, "--filter", label]).stdout.strip()
               for args in (["ps", "-aq"], ["network", "ls", "-q"], ["volume", "ls", "-q"]))


def run(args):
    private_root = Path(__file__).resolve().parents[1] / ".local"
    if not args.output.resolve().is_relative_to(private_root.resolve()):
        raise ValueError("Raw smoke output must stay inside the product's ignored .local directory")
    index = validate_index(json.loads(args.index.read_text()))
    identity = index["buildIdentity"]
    if identity["module"] != "board-api" or file_digest(args.agent) != AGENT_SHA:
        raise ValueError("This smoke requires board-api and the pinned OTel 2.33.1 agent")
    artifact = args.target / ".local/artifacts" / identity["build"] / "board-api.jar"
    if file_digest(artifact) != identity["artifactSha256"]:
        raise ValueError("Deployment artifact differs from index")
    worker_identity = properties(artifact.with_name("activity-worker.properties"))
    worker_artifact = artifact.with_name("activity-worker.jar")
    if (worker_identity["module"] != "activity-worker" or
            any(worker_identity[k] != identity[k] for k in ("repository", "revision", "build")) or
            file_digest(worker_artifact) != worker_identity["artifactSha256"]):
        raise ValueError("Worker must come from the same actual build")
    before = active_containers()
    args.output.mkdir(mode=0o700)
    settings = {"otel.traces.sampler": "always_on", "otel.traces.exporter": "logging-otlp",
                "otel.metrics.exporter": "none", "otel.logs.exporter": "none",
                "otel.bsp.schedule.delay": "100", "otel.bsp.max.queue.size": "2048",
                "otel.bsp.max.export.batch.size": "512", "otel.service.name": "boot-evidence-board-api",
                "otel.instrumentation.methods.include": METHODS,
                "otel.instrumentation.jdbc.query-sanitization.enabled": "true",
                "otel.instrumentation.jdbc.experimental.capture-query-parameters": "false"}
    config = digest({"agentSha256": AGENT_SHA, "settings": settings})
    resource = {BUILD_KEYS[key]: value for key, value in identity.items()}
    resource["jjamtong.config.sha256"] = config
    options = "-javaagent:/otel/agent.jar " + " ".join("-D" + key + "=" + value for key, value in sorted(settings.items()))
    options += " -Dotel.resource.attributes=" + ",".join(key + "=" + value for key, value in resource.items())
    model = json.loads(command(["docker", "compose", "-f", args.target / "compose.yaml", "config", "--format", "json"]).stdout)
    isolate(model, identity["build"], cached=args.cached_images)
    password = temporary_store(model) if args.temporary_store else None
    dsn = None if args.temporary_store else os.environ["JJAMTONG_EVIDENCE_DSN"]
    project = model["name"]
    if project_resources(project):
        raise ValueError("Smoke project already exists; never take over another run")
    board = model["services"]["board-api"]
    board["environment"]["JAVA_TOOL_OPTIONS"] = options
    board["volumes"] = [{"type": "bind", "source": str(args.agent.resolve()),
                         "target": "/otel/agent.jar", "read_only": True}]
    board["mem_limit"] = "768m"
    compose_file = args.output / "compose.json"
    compose_file.write_text(json.dumps(model, indent=2) + "\n")
    compose = ["docker", "compose", "-p", project, "-f", compose_file]
    report = None
    command(compose + ["config", "--quiet"])
    try:
        if not args.cached_images:
            command(compose + ["build", "board-api", "activity-worker"])
        flags = ["--no-build", "--pull", "never"] if args.cached_images else []
        command(compose + ["up", "-d", *flags], timeout=180)
        if args.temporary_store:
            db_port = local_port(compose, "evidence-store", 5432)
            wait_for(lambda: command(compose + ["exec", "-T", "evidence-store", "pg_isready",
                                               "-h", "127.0.0.1", "-U", "evidence", "-d", "evidence"],
                                     check=False).returncode == 0, seconds=30)
            dsn = f"postgresql://evidence:{password}@127.0.0.1:{db_port}/evidence"
        board_port = local_port(compose, "board-api")
        worker_port = local_port(compose, "activity-worker")
        for port, expected in ((board_port, identity), (worker_port, worker_identity)):
            runtime = wait_for(lambda: request(port, "/evidence/build")[1], seconds=120)
            check_runtime(runtime, expected)
        trace_id, parent = uuid.uuid4().hex, uuid.uuid4().hex[:16]
        code, post = request(board_port, "/posts", {"title": "synthetic boot evidence", "content": "synthetic only"},
                             "00-" + trace_id + "-" + parent + "-01")
        if code != 201:
            raise AssertionError("Actual POST did not succeed")
        wait_for(lambda: request(board_port, "/_test/outbox/" + post["id"])[1][0]["published"], seconds=30)
        wait_for(lambda: len(request(worker_port, "/activities/" + post["id"])[1]) == 1, seconds=30)
        time.sleep(1)
        raw = args.output / "board-private.log"
        raw.write_text(command(compose + ["logs", "--no-color", "--no-log-prefix", "board-api"]).stdout)
        collection = read_otlp(raw)
        store = PostgresEvidenceStore(dsn)
        store.initialize()
        created = store.publish(args.tenant, index)
        ref = SnapshotRef(args.tenant, index["analysisRunId"], index["indexSha256"])
        reader = EvidenceReader(store, store)
        observed = reader.trace(ref, collection, trace_id, config)
        methods = [s for s in observed["spans"] if s["class"]]
        unique = {(s["class"], s["method"]) for s in methods if s["symbolStatus"] == "unique-name-resolved"}
        required = {("io.jjamtong.sandbox.board.BoardController", "create"),
                    *( ("io.jjamtong.sandbox.board.PostWriteService", name) for name in ("create", "normalizeTitle", "appendEvent"))}
        if not required <= unique:
            raise AssertionError("Actual Controller/Service/private methods must resolve in the exact stored index")
        overloads = [s for s in methods if s["method"] == "validate"]
        if not overloads or any(s["symbolStatus"] != "UNRESOLVED_CODE_SYMBOL" or len(s["symbolCandidates"]) != 2 for s in overloads):
            raise AssertionError("Actual validate overloads must remain explicit unresolved candidates")
        graphs = {}
        for analyzer in ("javaparser", "wala"):
            root = next(m for m in index["staticEvidence"][analyzer]["methods"]
                        if m["class"].endswith(".BoardController") and m["name"] == "create")
            root_key = tuple(root[k] for k in ("module", "class", "name", "descriptor"))
            graph = reader.graph(GraphRequest(ref, analyzer, root_key))
            if not any(e["caller"]["class"].endswith(".BoardController") and e["target"]["class"].endswith(".PostWriteService") and e["target"]["name"] == "create" for e in graph.calls):
                raise AssertionError("Stored graph must preserve Controller -> Service candidate")
            graphs[analyzer] = asdict(graph)
        other = validate_index(json.loads(args.other_index.read_text()))
        if other["buildIdentity"] == identity:
            raise AssertionError("Negative control must be a different real build")
        store.publish(args.tenant, other)
        other_ref = SnapshotRef(args.tenant, other["analysisRunId"], other["indexSha256"])
        other_result = reader.trace(other_ref, collection, trace_id, config)
        if other_result["status"] != "MISMATCH" or other_result["spans"]:
            raise AssertionError("Actual trace must be rejected by the other actual build index")
        wrong = json.loads(json.dumps(collection))
        for span in wrong["spans"]:
            span["resource"]["build"] += "-other"
        rejected = reader.trace(ref, wrong, trace_id, config)
        if rejected["status"] != "MISMATCH" or rejected["spans"]:
            raise AssertionError("A different build must never attach")
        try:
            reader.graph(GraphRequest(SnapshotRef(args.tenant, ref.run_id, "0" * 64), "wala", root_key))
        except VersionMismatch:
            pass
        else:
            raise AssertionError("Wrong index hash must be rejected")
        report = {"schema": "jjamtong.boot-evidence-smoke.v1", "buildIdentity": identity,
                  "analysisRunId": ref.run_id, "indexSha256": ref.index_sha256,
                  "staticInput": index["input"], "analysisProvenance": index["provenance"],
                  "agentSha256": AGENT_SHA, "telemetryConfigSha256": config,
                  "httpStatus": code, "runtimeArtifactVerified": True,
                  "temporaryStore": args.temporary_store,
                  "workerArtifactVerified": True, "cachedImages": args.cached_images,
                  "outboxPublished": True, "consumerEffects": 1, "storeCreated": created,
                  "trace": observed, "graphs": graphs, "wrongBuildStatus": rejected["status"],
                  "wrongHashRejected": True, "otherSnapshot": {"ref": asdict(other_ref), "buildIdentity": other["buildIdentity"], "traceStatus": other_result["status"]}, "rawLogSha256": file_digest(raw),
                  "rawLogBytes": raw.stat().st_size, "collectionInputReasons": collection["collectionReasons"],
                  "limitations": ["One local board-api POST, not continuous trace ingestion or enterprise capacity.",
                                  "Runtime names do not carry JVM descriptors; overloads remain unresolved.",
                                  "Scheduled outbox/Kafka continuity is not validated by this same-request trace."]}
    finally:
        # Only this project's resources are ours. Parallel jobs can start or stop independently.
        images = [] if args.cached_images else ["--rmi", "local"]
        cleanup = command(compose + ["down", "--volumes", "--timeout", "15", *images], check=False)
        if cleanup.returncode or project_resources(project):
            raise AssertionError("Smoke project cleanup failed")
        if report is not None:
            report["baselineContainersPreserved"] = set(before).issubset(active_containers())
            (args.output / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"traceStatus": report["trace"]["status"], "methods": len(methods), "wrongBuild": rejected["status"]}))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("target", "index", "other-index", "agent", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--temporary-store", action="store_true",
                   help="Use a disposable local postgres:17.11 container, ignoring JJAMTONG_EVIDENCE_DSN")
    p.add_argument("--cached-images", action="store_true", help="Use existing local smoke images without building or pulling")
    p.add_argument("--tenant", default="playground-boot-local")
    run(p.parse_args())


if __name__ == "__main__":
    main()
