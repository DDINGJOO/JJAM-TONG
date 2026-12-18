"""Loopback-only v2 full-bundle experiment. Run each strategy in a fresh process."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import resource
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from jjamtong.tools.method_evidence.evidence import digest
from jjamtong.tools.service_analysis import live, test_live_v2
from .run import request, WorkspaceServer, SERVICE_ROUTES

# Frozen local probe budget. Wall times include the loopback client.
CLIENTS = 4
POLL = 0.01
NORMAL_ROUNDS = 32
TRANSITION_ROUNDS = 12
P95_MS = 1500
RSS_LIMIT = 512 * 1024**2
VERSIONS = ("current", "baseline")


def prepare(fixture, name):
    """Distinct file, build, run, log and inventory identities per generation/version."""
    parts, bindings, evidence = {}, [], []
    for version in VERSIONS:
        tag = name + "-" + version
        files = fixture.bundle(tag)
        base = files["current"].parent
        source = json.loads(files["current"].read_bytes())
        source["service"]["name"] = tag
        files["current"].write_text(json.dumps(source))
        parts[version] = files["current"]
        runtime = json.loads(files["runtime"].read_bytes())["bindings"][0]
        index = json.loads(Path(runtime["index"]).read_bytes())
        manifest = json.loads(Path(runtime["manifest"]).read_bytes())
        index["buildIdentity"]["build"] = manifest["build"] = index["analysisRunId"] = tag
        del index["indexSha256"]
        index["indexSha256"] = digest(index)
        for key, data in (("index", index), ("manifest", manifest)):
            path = base / (key + ".json")
            path.write_text(json.dumps(data))
            runtime[key] = str(path)
        runtime.update(version=version, ref={"runId": tag, "indexSha256": index["indexSha256"]})
        bindings.append(runtime)
        log = json.loads(files["log"].read_bytes())
        for attr in log["resourceLogs"][0]["resource"]["attributes"]:
            if attr["key"] == "jjamtong.build":
                attr["value"]["stringValue"] = tag
        files["log"].write_text(json.dumps(log))
        config = json.loads(files["evidence_inputs"].read_bytes())["bindings"][0]
        config.update(version=version, ref=runtime["ref"])
        for kind, file_key in (("logs", "log"), ("sbom", "sbom")):
            config[kind]["input"] = str(files[file_key].relative_to(fixture.base))
            parts[version + "-" + file_key] = files[file_key]
        evidence.append(config)
    for role, schema, entries in (("runtime", "runtime-binding", bindings),
                                  ("evidence_inputs", "evidence-inputs", evidence)):
        parts[role] = fixture.base / (name + "-" + role + ".json")
        parts[role].write_text(json.dumps({"schema": "jjamtong.service-" + schema + ".v1", "bindings": entries}))
    fixture.publish(name, parts)
    return parts, fixture.pointer.read_bytes()


def replace(path, raw):
    tmp = path.with_suffix(".new")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


class TimedLock:
    def __init__(self, lock, counts):
        self.lock, self.counts = lock, counts

    def __enter__(self):
        started = time.perf_counter_ns()
        self.lock.acquire()
        self.counts["lockWaitNs"] += time.perf_counter_ns() - started
        self.counts["locks"] += 1

    def __exit__(self, *_):
        self.lock.release()


@contextmanager
def instrument(strategy, counts):
    """Only this process's publication boundary is instrumented, under its existing lock."""
    read, parse, build = live._read, live._json, live._v2_workspace
    last = None

    def read_input(path, limit):
        counts["reads"] += 1
        raw = read(path, limit)
        counts["readBytes"] += len(raw)
        return raw

    def parse_input(raw):
        counts["parses"] += 1
        counts["parseBytes"] += len(raw)
        return parse(raw)

    def sha(raw):
        counts["hashes"] += 1
        counts["hashBytes"] += len(raw)
        return hashlib.sha256(raw)

    def construct(base, value, store):
        nonlocal last
        if strategy == "rehash-reuse" and last is not None and value == last[0]:
            # A previously validated, identical pointer fixes paths, budgets and all digests.
            # Reapply containment, regular-file, byte limit and SHA checks on every request.
            capture = live._Capture(base)
            for key, limit in (("current", live.MAX_INPUT_BYTES), ("baseline", live.MAX_INPUT_BYTES),
                               ("runtime", live.MAX_CONFIG_BYTES)):
                if value[key] is not None:
                    capture.verify(value[key], limit)
            evidence = value["evidenceInputs"]
            if evidence is not None:
                capture.verify(evidence["config"], live.MAX_CONFIG_BYTES)
                for entry in evidence["dependencies"]:
                    capture.verify(entry, live.MAX_EVIDENCE_BYTES)
            counts["reuses"] += 1
            return last[1]
        counts["constructs"] += 1
        workspace = build(base, value, store)
        if strategy == "rehash-reuse":
            last = value, workspace
        return workspace

    with patch.multiple(live, _read=read_input, _json=parse_input, _v2_workspace=construct,
                        hashlib=SimpleNamespace(sha256=sha)):
        yield


def verify(code, body, expected, version, route, pinned, invalid_external=False):
    if pinned:
        if code != 409 or "buildIdentity" in body or "logs" in body:
            raise AssertionError("obsolete pin served")
        return "409", None
    if code != 200 or not body:
        raise AssertionError(("http", code))
    generation = body["workspaceGeneration"]
    status = body["workspaceStatus"]
    if generation not in expected or status["status"] != expected[generation] or status["generation"] != generation:
        raise AssertionError(("unexpected generation", generation, status))
    if invalid_external:
        if "buildIdentity" in body or "ref" in body or body.get("traces"):
            raise AssertionError("invalid external identity retained")
        if route == "runtime":
            if body["availability"] != "MISMATCH" or body["reasons"] != ["RUNTIME_BINDING_MISMATCH"]:
                raise AssertionError("invalid runtime accepted")
        else:
            for kind, field in (("logs", "items"), ("sbom", "components")):
                if (body[kind]["status"] != "UNRESOLVED" or body[kind][field]
                        or body[kind]["reasons"] != ["RUNTIME_BINDING_MISMATCH"]):
                    raise AssertionError("invalid runtime exposed evidence")
        return "RUNTIME_BINDING_MISMATCH", generation
    tag = generation + "-" + version
    identities = [body["snapshotIdentity"]["name"], body["buildIdentity"]["build"], body["ref"]["runId"]]
    if route == "runtime":
        if body["availability"] != "LINKED" or not body["traces"]:
            raise AssertionError("runtime unavailable")
    else:
        if body["logs"]["status"] != "MATCHED" or body["sbom"]["status"] != "PARTIAL":
            raise AssertionError("unexpected evidence status")
        identities.extend([body["logs"]["items"][0]["resource"]["build"], body["sbom"]["components"][0]["name"]])
    if any(identity != tag for identity in identities):
        raise AssertionError(("mixed evidence", identities, tag))
    return status["status"], generation


def batch(port, counts, expected, rounds, *, pinned=False, switch=None, invalid_external=False):
    counts.clear()
    barrier = threading.Barrier(CLIENTS, timeout=30)
    def client(slot):
        route = ("evidence-inputs", "runtime")[slot // 2]
        version = VERSIONS[slot % 2]
        path = f"/api/service/{route}?method_id=handler&version={version}"
        if pinned:
            path += "&workspace_generation=alpha"
        barrier.wait()
        values = []
        for i in range(rounds):
            code, body, elapsed = request(port, path)
            status, generation = verify(code, body, expected, version, route, pinned, invalid_external)
            values.append((status, generation, round(elapsed * 1000, 3)))
            if i + 1 < rounds:
                time.sleep(POLL)
        return values

    start, cpu = time.perf_counter(), time.process_time()
    with ThreadPoolExecutor(max_workers=CLIENTS) as pool:
        futures = [pool.submit(client, slot) for slot in range(CLIENTS)]
        if switch:
            switch()
        rows = [future.result() for future in futures]
    wall, cpu = time.perf_counter() - start, time.process_time() - cpu
    latency = sorted(ms for row in rows for _, _, ms in row)
    percentiles = {f"p{p}": latency[math.ceil(len(latency)*p/100)-1] for p in (50, 95, 99)}
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    if counts["locks"] != len(latency):
        raise AssertionError("one validation required per request")
    return dict(wallSeconds=round(wall, 5), cpuSeconds=round(cpu, 5), maxRssBytes=rss,
                requestsPerSecond=round(len(latency)/wall, 2), overhead=dict(counts),
                outcome=dict(Counter(s for row in rows for s, _, _ in row)),
                generations=dict(Counter(g for row in rows for _, g, _ in row if g)),
                latencyMs=percentiles, samplesMs=[[ms for _, _, ms in row] for row in rows],
                budgetMet=percentiles["p95"] <= P95_MS and rss <= RSS_LIMIT)


@contextmanager
def fixture_pair():
    fixture = test_live_v2.LiveV2Test()
    with patch.dict(os.environ, GIT_AUTHOR_DATE="2026-12-18T00:00:00Z",
                    GIT_COMMITTER_DATE="2026-12-18T00:00:00Z"):
        fixture.setUp()
    try:
        alpha, a = prepare(fixture, "alpha")
        _, b = prepare(fixture, "bravo")
        replace(fixture.pointer, a)
        yield fixture, alpha, a, b
    finally:
        fixture.tearDown()


def run(strategy):
    counts = Counter()
    with fixture_pair() as (fixture, alpha, a, b), instrument(strategy, counts):
        workspace = live.LiveSourceWorkspace(fixture.pointer, fixture.fixture.fixture.store)
        workspace._lock = TimedLock(workspace._lock, counts)
        with WorkspaceServer(workspace, 0, assets={}, routes=SERVICE_ROUTES) as server:
            port = server.server_port
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            phases = {}
            try:
                phases["normal"] = batch(port, counts, {"alpha": "CURRENT"}, NORMAL_ROUNDS)
                for role, path in alpha.items():
                    original = path.read_bytes()
                    for fault in ("replace", "delete", "corrupt"):
                        if fault == "replace":
                            replace(path, original + b" ")
                        elif fault == "delete":
                            path.unlink()
                        else:
                            path.write_bytes(b"{")
                        phases[f"{role}/{fault}"] = batch(port, counts, {"alpha": "STALE"}, 1)
                        replace(path, original)
                        if workspace.pipeline_status({})["status"] != "CURRENT":
                            raise AssertionError("did not recover")
                bindings = json.loads(alpha["runtime"].read_bytes())["bindings"]
                for role in ("index", "manifest", "artifact"):
                    paths = {Path(binding[role]) for binding in bindings}
                    saved = {path: path.read_bytes() for path in paths}
                    for fault in ("replace", "delete"):
                        for path in paths:
                            if fault == "delete":
                                path.unlink()
                            else:
                                replace(path, b"{}")
                        phases[f"external/{role}/{fault}"] = batch(
                            port, counts, {"alpha": "CURRENT"}, 1, invalid_external=True)
                        for path, raw in saved.items():
                            replace(path, raw)
                phases["external/recovered"] = batch(port, counts, {"alpha": "CURRENT"}, 1)

                def alternate():
                    for n in range(40):
                        time.sleep(POLL)
                        replace(fixture.pointer, a if n % 2 else b)
                phase = batch(port, counts, {"alpha": "CURRENT", "bravo": "CURRENT"},
                              TRANSITION_ROUNDS, switch=alternate)
                if set(phase["generations"]) != {"alpha", "bravo"}:
                    raise AssertionError("both publications must be observed")
                phases["overlap"] = phase
                replace(fixture.pointer, b)
                phases["switched"] = batch(port, counts, {"bravo": "CURRENT"}, 1)
                phases["oldPin"] = batch(port, counts, {}, 1, pinned=True)
            finally:
                server.shutdown()
                thread.join(timeout=10)
        return dict(strategy=strategy, python=platform.python_version(), host=platform.system()+"-"+platform.machine(),
                    sizes={key: path.stat().st_size for key, path in alpha.items()}, pointerBytes=len(a),
                    experimentSha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    readerSha256=hashlib.sha256(Path(live.__file__).read_bytes()).hexdigest(), phases=phases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("strategy", choices=("reconstruct", "rehash-reuse"))
    print(json.dumps(run(parser.parse_args().strategy), ensure_ascii=False, separators=(",", ":")))
