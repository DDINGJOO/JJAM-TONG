"""Bounded, stdlib-only HTTP experiment for the local workspace publication reader.

This is deliberately an experiment wrapper.  It does not alter the service
reader, its publication contract, or the normal local QA server.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import signal
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from jjamtong.tools.evidence_web.server import WorkspaceServer
from jjamtong.tools.service_analysis import live
from jjamtong.tools.service_analysis.__main__ import SERVICE_ROUTES

MIB = 1024 * 1024
SOURCE_LIMIT = 64 * MIB
RAW_LIMIT = 10 * MIB
PORT = 28864
SMALL_REQUESTS_PER_CLIENT = 3


def _json(path: Path, value: object, *, pad_to: int | None = None) -> None:
    raw = json.dumps(value, separators=(",", ":")).encode()
    if pad_to is not None:
        if len(raw) > pad_to:
            raise ValueError("fixture exceeds declared budget")
        raw += b" " * (pad_to - len(raw))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def _snapshot(name: str) -> dict:
    return {
        "schema": "jjamtong.service-source.v1",
        "service": {"name": name, "revision": "a" * 40, "dirty": False,
                    "sourceSha256": "b" * 64, "capturedAt": "2026-11-19T00:00:00Z",
                    "scope": "SOURCE_DECLARATIONS", "runtime": "not-collected", "artifact": "not-linked"},
        "metrics": {"sourceFiles": 1, "parsedFiles": 1, "failedFiles": 0, "methodCount": 1,
                    "routeCount": 1, "edgeCount": 0, "unresolvedCallCount": 0,
                    "abstractDeclarations": 0, "analysisSeconds": 0, "maxRssBytes": 0},
        "modules": [{"id": "fixture", "name": "fixture", "sourceFiles": 1, "methods": 1, "routes": 1}],
        "limitations": [],
        "methods": [{"id": "handler", "module": "fixture", "className": "sample.Board", "name": "read",
                     "signature": "read()", "path": "src/Board.java", "line": 1, "kind": "method",
                     "visibility": "public", "abstract": False, "static": False, "noiseReasons": []}],
        "endpoints": [{"id": "health", "module": "fixture", "httpMethod": "GET", "path": "/health",
                       "controller": "sample.Board", "handlerId": "handler", "resolution": "literal",
                       "source": {"path": "src/Board.java", "line": 1}, "notes": []}],
        "edges": [], "calls": [], "diagnostics": {},
    }


def make_fixtures(root: Path) -> dict:
    """Create two separate current/baseline source paths in each fixture size."""
    result = {}
    for size, padding in (("small", None), ("max64mib", SOURCE_LIMIT)):
        base = root / size
        current, baseline = base / "current.json", base / "baseline.json"
        _json(current, _snapshot(f"{size}-current"), pad_to=padding)
        _json(baseline, _snapshot(f"{size}-baseline"), pad_to=padding)
        # v2 captures these explicitly. They are valid declarations but source-only
        # requests do not claim a runtime binding or parse their contents.
        runtime = base / "runtime.json"
        _json(runtime, {"schema": "jjamtong.service-runtime-binding.v1", "bindings": []},
              pad_to=MIB if padding else None)
        config = base / "inputs" / "bindings.json"
        log_current, log_baseline = config.parent / "current-raw.json", config.parent / "baseline-raw.json"
        sbom_current, sbom_baseline = config.parent / "current-sbom.json", config.parent / "baseline-sbom.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        raw_size = RAW_LIMIT if padding else 4096
        for raw in (log_current, log_baseline, sbom_current, sbom_baseline):
            raw.write_bytes(b"{}" + b" " * (raw_size - 2))
        _json(config, {"schema": "jjamtong.service-evidence-inputs.v1", "bindings": [
            {"version": "current", "ref": {"runId": "run", "indexSha256": "c" * 64},
             "logs": {"input": log_current.name, "tenant": "tenant", "source": "source",
                      "telemetryConfigSha256": "d" * 64},
             "sbom": {"input": sbom_current.name, "documentSha256": "e" * 64,
                      "artifactSha256": "f" * 64}},
            {"version": "baseline", "ref": {"runId": "run", "indexSha256": "c" * 64},
             "logs": {"input": log_baseline.name, "tenant": "tenant", "source": "source",
                      "telemetryConfigSha256": "d" * 64},
             "sbom": {"input": sbom_baseline.name, "documentSha256": "e" * 64,
                      "artifactSha256": "f" * 64}},
        ]}, pad_to=MIB if padding else None)
        pointer = base / "workspace.json"
        live.publish_workspace(pointer, generation=f"{size}-a", current=current, baseline=baseline,
                               runtime=runtime, schema=live.SCHEMA_V2, evidence_inputs=config)
        if padding:
            content = pointer.read_bytes()
            pointer.write_bytes(content + b" " * (64 * 1024 - len(content)))
        result[size] = {"base": base, "pointer": pointer, "current": current, "baseline": baseline,
                        "runtime": runtime, "config": config, "raw": (log_current, log_baseline, sbom_current, sbom_baseline)}
    return result


class InstrumentedServer(WorkspaceServer):
    def __init__(self, workspace, port: int, receipt: Path):
        self.receipt = receipt
        self.lock = threading.Lock()
        self.counts = {"read": 0, "readBytes": 0, "hash": 0, "parse": 0, "construct": 0, "requests": 0,
                       "lockWaitNanoseconds": None}
        super().__init__(workspace, port, assets={}, routes=SERVICE_ROUTES)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            # This is server thread lifetime, not a generic internal lock metric.
            with self.lock:
                self.counts["requests"] += 1
            self._write_receipt()

    def _write_receipt(self):
        usage = resource.getrusage(resource.RUSAGE_SELF)
        ps_rss = None
        try:
            ps_rss = int(subprocess.check_output(("ps", "-o", "rss=", "-p", str(os.getpid())), text=True).strip()) * 1024
        except (OSError, ValueError, subprocess.CalledProcessError):
            pass
        with self.lock:
            data = {"counters": dict(self.counts), "cpuSeconds": usage.ru_utime + usage.ru_stime,
                    "maxRss": usage.ru_maxrss, "maxRssUnit": "bytes on macOS; KiB elsewhere",
                    "psRssBytes": ps_rss, "pid": os.getpid(),
                    "unavailable": ["LiveSourceWorkspace internal lock wait is not separately exposed by the production reader"]}
            temporary = self.receipt.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, sort_keys=True))
            os.replace(temporary, self.receipt)


def serve(pointer: Path, port: int, receipt: Path) -> None:
    counters = {"read": 0, "readBytes": 0, "hash": 0, "parse": 0, "construct": 0, "lockWaitNanoseconds": None}
    original_read, original_json, original_v2 = live._read, live._json, live._v2_workspace
    original_sha256 = live.hashlib.sha256
    def counted_read(path, limit):
        value = original_read(path, limit); counters["read"] += 1; counters["readBytes"] += len(value); return value
    def counted_json(raw): counters["parse"] += 1; return original_json(raw)
    def counted_v2(*args, **kwargs): counters["construct"] += 1; return original_v2(*args, **kwargs)
    def counted_sha256(*args, **kwargs): counters["hash"] += 1; return original_sha256(*args, **kwargs)
    live._read, live._json, live._v2_workspace, live.hashlib.sha256 = counted_read, counted_json, counted_v2, counted_sha256
    workspace = live.LiveSourceWorkspace(pointer)
    # Startup proves the initial bundle only; all reported counters start at HTTP request zero.
    for key, value in tuple(counters.items()):
        if value is not None:
            counters[key] = 0
    server = InstrumentedServer(workspace, port, receipt)
    server.counts.update(counters)
    # Feed the instrumentation counters into the receipt after every service request.
    original_write = server._write_receipt
    def write():
        server.counts.update(counters); original_write()
    server._write_receipt = write
    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    print(json.dumps({"ready": server.server_port}), flush=True)
    server.serve_forever(poll_interval=0.05)
    server.server_close(); server._write_receipt()


def request(port: int, path: str, timeout: float = 30) -> tuple[int, dict | None, float]:
    started = time.perf_counter()
    try:
        with urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
            return response.status, json.load(response), time.perf_counter() - started
    except HTTPError as error:
        try:
            body = json.load(error)
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        return error.code, body, time.perf_counter() - started


def start_server(pointer: Path, receipt: Path, port: int) -> subprocess.Popen:
    command = [sys.executable, "-m", "experiments.workspace_validation_capacity.run", "serve",
               "--pointer", str(pointer), "--port", str(port), "--receipt", str(receipt)]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = process.stdout.readline().strip()
    if process.poll() is not None or not ready:
        raise RuntimeError("QA server did not start: " + process.stderr.read())
    if json.loads(ready).get("ready") != port:
        raise RuntimeError("QA server bound an unexpected port")
    return process


def stop_server(process: subprocess.Popen) -> dict:
    process.terminate()
    try: process.wait(timeout=10)
    except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
    result = {"exitCode": process.returncode, "stderr": process.stderr.read()[-1000:]}
    if result["exitCode"] != 0 or result["stderr"]:
        raise RuntimeError("Experiment server did not shut down cleanly: " + repr(result))
    return result


def batch(port: int, clients: int, each: int, *, pinned: str | None = None) -> dict:
    path = "/api/service/summary" + ("?" + urlencode({"workspace_generation": pinned}) if pinned else "")
    started = time.perf_counter()
    def client_requests(_client):
        return [request(port, path) for _ in range(each)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
        responses = [response for client in pool.map(client_requests, range(clients)) for response in client]
    wall = time.perf_counter() - started
    codes = {}; generations = {}; statuses = {}; latencies = []; identities = {}
    for code, body, elapsed in responses:
        codes[str(code)] = codes.get(str(code), 0) + 1; latencies.append(elapsed)
        if body:
            generation = body.get("workspaceGeneration")
            if generation: generations[generation] = generations.get(generation, 0) + 1
            if generation:
                pair = generation + "|" + str(body.get("service", {}).get("name"))
                identities[pair] = identities.get(pair, 0) + 1
            state = body.get("workspaceStatus", {}).get("status")
            if state: statuses[state] = statuses.get(state, 0) + 1
    return {"clients": clients, "requestsPerClient": each, "codes": codes, "generations": generations,
            "statuses": statuses, "sourceIdentityPairs": identities, "wallSeconds": wall, "throughputRequestsPerSecond": len(responses) / max(wall, 1e-9),
            "latenciesSeconds": latencies}


def mutate_and_assert(fixture: dict, port: int) -> dict:
    """Exercise corruption, replacement, deletion and recovery while HTTP clients read."""
    checks = []
    originals = {key: Path(value).read_bytes() for key, value in fixture.items() if key in {"current", "runtime", "config"}}
    originals.update({str(path): path.read_bytes() for path in fixture["raw"]})
    targets = [fixture["current"], fixture["runtime"], fixture["config"], fixture["raw"][0]]
    for index, target in enumerate(targets):
        if index == 2:
            target.unlink()  # deletion
        elif index == 1:
            replacement = target.with_suffix(".replacement")
            replacement.write_bytes(b"{")
            os.replace(replacement, target)  # replacement
        else:
            target.write_bytes(b"{")  # corruption
        result = batch(port, 8, SMALL_REQUESTS_PER_CLIENT)
        if result["codes"] != {"200": 24} or result["generations"] != {"small-a": 24} or result["statuses"] != {"STALE": 24}:
            raise AssertionError(f"stale whole-last-bundle failure for {target.name}: {result}")
        checks.append({"target": target.name, "result": result})
        target.write_bytes(originals.get(str(target), originals.get(next((key for key, value in fixture.items() if value == target), ""))))
        recovered = batch(port, 1, SMALL_REQUESTS_PER_CLIENT)
        if recovered["statuses"] != {"CURRENT": 3}:
            raise AssertionError(f"recovery failure for {target.name}: {recovered}")
    # Publish B, then require stale pins to be rejected rather than substituted.
    current_b, baseline_b = fixture["base"] / "current-b.json", fixture["base"] / "baseline-b.json"
    _json(current_b, _snapshot("small-current-b")); _json(baseline_b, _snapshot("small-baseline-b"))
    live.publish_workspace(fixture["pointer"], generation="small-b", current=current_b, baseline=baseline_b,
                           runtime=fixture["runtime"], schema=live.SCHEMA_V2, evidence_inputs=fixture["config"])
    switched = batch(port, 8, SMALL_REQUESTS_PER_CLIENT)
    pinned = batch(port, 8, SMALL_REQUESTS_PER_CLIENT, pinned="small-a")
    if switched["generations"] != {"small-b": 24} or switched["codes"] != {"200": 24} or pinned["codes"] != {"409": 24}:
        raise AssertionError(f"generation handoff failure: {switched}; {pinned}")
    return {"mutations": checks, "switch": switched, "oldGeneration": pinned}


def concurrent_pointer_switch_and_assert(fixture: dict, port: int) -> dict:
    """Overlap atomic pointer publication with readers without weakening validation.

    Both source bundles exist before the writer starts.  A response may observe
    either generation, but its generation and source name must be from the same
    accepted bundle; this does not test mutable dependency-file replacement.
    """
    current_b, baseline_b = fixture["base"] / "concurrent-current-b.json", fixture["base"] / "concurrent-baseline-b.json"
    _json(current_b, _snapshot("small-current-concurrent-b"))
    _json(baseline_b, _snapshot("small-baseline-concurrent-b"))
    started = threading.Event()
    failures = []

    def writer():
        started.wait(timeout=5)
        try:
            for index in range(20):
                if index % 2:
                    live.publish_workspace(fixture["pointer"], generation="small-concurrent-a",
                                           current=fixture["current"], baseline=fixture["baseline"],
                                           runtime=fixture["runtime"], schema=live.SCHEMA_V2,
                                           evidence_inputs=fixture["config"])
                else:
                    live.publish_workspace(fixture["pointer"], generation="small-concurrent-b",
                                           current=current_b, baseline=baseline_b,
                                           runtime=fixture["runtime"], schema=live.SCHEMA_V2,
                                           evidence_inputs=fixture["config"])
        except Exception as error:  # keep a writer failure distinct from reader evidence
            failures.append(repr(error))

    thread = threading.Thread(target=writer)
    thread.start()
    started.set()
    readers = batch(port, 8, 10)
    thread.join(timeout=10)
    if thread.is_alive() or failures:
        raise AssertionError(f"concurrent publisher did not finish: alive={thread.is_alive()} failures={failures}")
    expected_pairs = {"small-concurrent-a|small-current", "small-concurrent-b|small-current-concurrent-b"}
    if readers["codes"] != {"200": 80} or readers["statuses"] != {"CURRENT": 80}:
        raise AssertionError(f"concurrent reader response failure: {readers}")
    if set(readers["sourceIdentityPairs"]) - expected_pairs:
        raise AssertionError(f"mixed generation/source response: {readers}")
    if not set(readers["generations"]).issubset({"small-concurrent-a", "small-concurrent-b"}):
        raise AssertionError(f"unexpected concurrent generation: {readers}")
    return {"writerPublications": 20, "readers": readers, "expectedSourceIdentityPairs": sorted(expected_pairs)}


def measure(output: Path, port: int) -> None:
    started = time.time(); output.mkdir(parents=True, exist_ok=True)
    fixtures = make_fixtures(output / "publication")
    all_results = {"command": sys.argv, "python": sys.version, "platform": platform.platform(), "port": port,
                   "budgets": {"sourceBytesEach": SOURCE_LIMIT, "rawDependencyBytesEach": RAW_LIMIT,
                               "uniqueRawDependencies": 4, "smallRawBytesEach": 4096,
                               "maxRuntimeConfigBytes": MIB, "maxEvidenceConfigBytes": MIB, "maxPointerBytes": 64 * 1024,
                               "smallRequestsPerClient": SMALL_REQUESTS_PER_CLIENT}, "fixtures": {}, "runs": {}}
    for name, fixture in fixtures.items():
        all_results["fixtures"][name] = {key: str(value) if not isinstance(value, tuple) else [str(item) for item in value]
                                         for key, value in fixture.items()}
        receipt = output / f"{name}-server-receipt.json"
        process = start_server(fixture["pointer"], receipt, port)
        run = {"sets": None, "integrity": None, "concurrentPointerSwitch": None}
        all_results["runs"][name] = run
        try:
            sets = {}
            for clients in (1, 4, 8):
                each = SMALL_REQUESTS_PER_CLIENT if name == "small" else 1
                sets[str(clients)] = batch(port, clients, each)
            run.update(sets=sets, integrity=mutate_and_assert(fixture, port) if name == "small" else None)
            if name == "small":
                run["concurrentPointerSwitch"] = concurrent_pointer_switch_and_assert(fixture, port)
        finally:
            run["server"] = stop_server(process)
        run["instrumentation"] = json.loads(receipt.read_text())
    all_results["elapsedSeconds"] = time.time() - started
    all_results["unavailable"] = ["per-request allocation", "worker process tree/isolation", "robust percentile/SLO", "external runtime binding"]
    all_results["sourceSha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    (output / "results.json").write_text(json.dumps(all_results, indent=2, sort_keys=True))
    print(json.dumps({"result": str(output / "results.json"), "elapsedSeconds": all_results["elapsedSeconds"]}))


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    serve_parser = sub.add_parser("serve")
    serve_parser.add_argument("--pointer", type=Path, required=True); serve_parser.add_argument("--port", type=int, required=True); serve_parser.add_argument("--receipt", type=Path, required=True)
    measure_parser = sub.add_parser("measure")
    measure_parser.add_argument("--output", type=Path, required=True); measure_parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if args.command == "serve": serve(args.pointer, args.port, args.receipt)
    else: measure(args.output, args.port)


if __name__ == "__main__":
    main()
