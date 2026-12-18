"""Run the bounded WALA strategy comparison on independently authored fixtures."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import zipfile

from experiments.callgraph_strategy.metrics import evaluate

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEPS = REPO / "tools/java-call-analysis/target/dependency"
ALGORITHMS = ("CHA", "0-CFA", "0-1-CFA", "NCFA-0", "NCFA-1")
DEFAULT_ALGORITHMS = ALGORITHMS[:3]
DEFAULT_MAX_RAW_BYTES = 16 * 1024 * 1024
ZERO_X_FLAGS = ["ALLOCATIONS", "SMUSH_STRINGS", "SMUSH_THROWABLES", "SMUSH_PRIMITIVE_HOLDERS", "SMUSH_MANY"]
POLICY_CONTRACTS = {
    "CHA": {"builderApi": "new CHACallGraph(IClassHierarchy, boolean).init(Iterable<Entrypoint>)",
            "configuredCallStringDepth": None, "configuredHeapAbstraction": None},
    "0-CFA": {"builderApi": "Util.makeZeroCFABuilder(Language, AnalysisOptions, IAnalysisCacheView, IClassHierarchy)",
              "configuredCallStringDepth": None},
    "0-1-CFA": {"builderApi": "Util.makeZeroOneCFABuilder(Language, AnalysisOptions, IAnalysisCacheView, IClassHierarchy)",
                "configuredCallStringDepth": None},
    "NCFA-0": {"builderApi": "Util.makeNCFABuilder(int, Language, AnalysisOptions, IAnalysisCacheView, IClassHierarchy)",
               "configuredCallStringDepth": 0},
    "NCFA-1": {"builderApi": "Util.makeNCFABuilder(int, Language, AnalysisOptions, IAnalysisCacheView, IClassHierarchy)",
               "configuredCallStringDepth": 1},
}
for _algorithm, _contract in POLICY_CONTRACTS.items():
    _ncfa = _algorithm.startswith("NCFA-")
    _contract.update({
        "runtimeBuilderClass": "com.ibm.wala.ipa.callgraph." + ("cha.CHACallGraph" if _algorithm == "CHA" else
            "propagation.cfa.nCFABuilder" if _ncfa else "propagation.cfa.ZeroXCFABuilder"),
        "runtimeContextSelectorClass": None if _algorithm == "CHA" else "com.ibm.wala.ipa.callgraph." + (
            "propagation.cfa.nCFAContextSelector" if _ncfa else "impl.DefaultContextSelector"),
        "runtimeInstanceKeyFactoryClass": None if _algorithm == "CHA" else
            "com.ibm.wala.ipa.callgraph.propagation.cfa.ZeroXInstanceKeys",
    })


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wait4_measure(command: list[str], deadline: float, stdout, stderr) -> dict:
    """Wait exactly once for this JVM, preserving child CPU and high-water RSS."""
    started = time.monotonic()
    process = subprocess.Popen(command, stdout=stdout, stderr=stderr)
    try:
        while True:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                process.returncode = os.waitstatus_to_exitcode(status)
                return {"exitCode": process.returncode, "timedOut": False,
                        "wallSeconds": time.monotonic() - started,
                        "cpuSeconds": usage.ru_utime + usage.ru_stime,
                        "maxRssBytes": usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024}
            if time.monotonic() >= deadline:
                process.kill()
                _, status, usage = os.wait4(process.pid, 0)
                process.returncode = os.waitstatus_to_exitcode(status)
                return {"exitCode": process.returncode, "timedOut": True,
                        "wallSeconds": time.monotonic() - started,
                        "cpuSeconds": usage.ru_utime + usage.ru_stime,
                        "maxRssBytes": usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024}
            time.sleep(0.02)
    finally:
        if process.returncode is None:
            process.kill()
            process.wait()


def deterministic_jar(classes: Path, artifact: Path) -> None:
    """Create a plain, sorted ZIP/JAR with fixed timestamps; no target code runs."""
    with zipfile.ZipFile(artifact, "w", compression=zipfile.ZIP_DEFLATED) as jar:
        for class_file in sorted(classes.rglob("*.class")):
            info = zipfile.ZipInfo(class_file.relative_to(classes).as_posix(), (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            jar.writestr(info, class_file.read_bytes())


def compile_probe(java_home: Path, destination: Path) -> dict:
    destination.mkdir(parents=True, exist_ok=True)
    command = [str(java_home / "bin/javac"), "--release", "17", "-cp", str(DEPS / "*"), "-d", str(destination), str(HERE / "StrategyProbe.java")]
    started = time.monotonic()
    completed = subprocess.run(command, text=True, capture_output=True, timeout=60)
    if completed.returncode:
        raise RuntimeError("StrategyProbe compilation failed: " + completed.stderr)
    return {"argv": command, "wallSeconds": time.monotonic() - started,
            "compilerStderr": completed.stderr,
            "sourceSha256": sha256(HERE / "StrategyProbe.java"),
            "classSha256": {path.relative_to(destination).as_posix(): sha256(path) for path in sorted(destination.rglob("*.class"))}}


def compile_fixture(java_home: Path, fixture: dict, destination: Path) -> dict:
    sources = sorted(Path(fixture["source_root"]).rglob("*.java"))
    if not sources:
        raise ValueError("fixture generated no Java sources")
    classes = destination / "classes"; classes.mkdir(parents=True)
    command = [str(java_home / "bin/javac"), "--release", "17", "-g", "-d", str(classes), *map(str, sources)]
    started = time.monotonic(); completed = subprocess.run(command, text=True, capture_output=True, timeout=60)
    if completed.returncode:
        raise RuntimeError("fixture compilation failed: " + completed.stderr)
    artifact = destination / "fixture.jar"; deterministic_jar(classes, artifact)
    return {"argv": command, "wallSeconds": time.monotonic() - started, "artifact": str(artifact),
            "artifactSha256": sha256(artifact), "artifactBytes": artifact.stat().st_size,
            "sourceFiles": len(sources), "sourceLines": sum(len(path.read_text().splitlines()) for path in sources),
            "sourceBytes": sum(path.stat().st_size for path in sources),
            "classFiles": len(list(classes.rglob("*.class"))),
            "sourceSha256": {path.relative_to(fixture["source_root"]).as_posix(): sha256(path) for path in sources}}


def valid_probe(path: Path, max_raw_bytes: int = DEFAULT_MAX_RAW_BYTES,
                expected_algorithm: str | None = None, *, allow_empty_calls: bool = False) -> dict:
    if not path.is_file() or not path.stat().st_size or path.stat().st_size > max_raw_bytes:
        raise ValueError("probe raw output missing, empty, or exceeds finite limit")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != "jjamtong.callgraph-strategy.v1" or payload.get("status") != "complete":
        raise ValueError("probe output is malformed or non-successful")
    algorithm = payload.get("algorithm")
    if (algorithm not in ALGORITHMS or (expected_algorithm is not None and algorithm != expected_algorithm)
            or payload.get("reflectionPolicy") != "NONE"
            or not payload.get("entrypoint") or not payload.get("includePackage")
            or not isinstance(payload.get("calls"), list) or (not payload["calls"] and not allow_empty_calls)
            or not isinstance(payload.get("methods"), list) or not payload["methods"]
            or not isinstance(payload.get("unresolved"), list)):
        raise ValueError("probe omitted required graph or policy records")
    policy = payload.get("analysisPolicy")
    if not isinstance(policy, dict):
        raise ValueError("probe omitted analysis policy evidence")
    contract = POLICY_CONTRACTS[algorithm]
    if not (set(contract) | {"configuredHeapAbstraction"}).issubset(policy):
        raise ValueError("probe omitted explicit policy fields")
    if algorithm.startswith("NCFA-") and type(policy["configuredCallStringDepth"]) is not int:
        raise ValueError("call-string depth must be an integer, excluding boolean")
    if any(policy.get(name) != value for name, value in contract.items()):
        raise ValueError("probe policy evidence does not match selected algorithm")
    heap = policy.get("configuredHeapAbstraction")
    if algorithm == "CHA":
        if heap is not None:
            raise ValueError("CHA probe reported unsupported heap abstraction evidence")
    elif (not isinstance(heap, dict)
          or heap.get("factory") != "com.ibm.wala.ipa.callgraph.propagation.cfa.ZeroXInstanceKeys"
          or type(heap.get("flags")) is not int
          or heap.get("flags") != (0 if algorithm == "0-CFA" else 31)
          or heap.get("flagNames") != ([] if algorithm == "0-CFA" else ZERO_X_FLAGS)):
        raise ValueError("probe omitted configured ZeroX heap abstraction evidence")
    for name in ("runtimeBuilderClass", "runtimeContextSelectorClass", "runtimeInstanceKeyFactoryClass"):
        value = policy.get(name)
        if algorithm == "CHA" and name != "runtimeBuilderClass":
            if value is not None:
                raise ValueError("CHA probe reported unsupported runtime policy component")
        elif not isinstance(value, str) or not value:
            raise ValueError("probe omitted runtime policy component")
    if not payload["calls"]:
        # A resolved, reachable API root may have no resolved application calls.
        # This exception does not accept missing output, methods, or root evidence.
        root_policy = payload.get("entrypointPolicy", {})
        if not isinstance(root_policy, dict) or not isinstance(payload.get("wholeGraph"), dict):
            raise ValueError("empty calls require root and graph objects")
        roots = root_policy.get("resolvedMethods")
        whole = payload.get("wholeGraph", {})
        if (root_policy.get("kind") != "exact-method"
                or root_policy.get("frameworkModel") != "NONE"
                or root_policy.get("requestedClass") != payload["entrypoint"]
                or not isinstance(roots, list) or len(roots) != 1
                or not isinstance(roots[0], dict)
                or type(whole.get("contextNodeCount")) is not int
                or whole["contextNodeCount"] <= 0):
            raise ValueError("empty calls require an explicit resolved API root and graph")
        root = roots[0]
        if (any(not isinstance(root.get(k), str) or not root[k] for k in ("class", "name", "descriptor"))
                or root["class"] != payload["entrypoint"]
                or root["name"] + root["descriptor"] != root_policy.get("requestedSelector")
                or not any(all(method.get(k) == root[k] for k in ("class", "name", "descriptor"))
                           and method.get("reachable") is True and method.get("abstract") is False
                           and method.get("native") is False
                           for method in payload["methods"] if isinstance(method, dict))):
            raise ValueError("empty calls require the exact concrete root to be reachable")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--algorithm", choices=ALGORITHMS, action="append")
    parser.add_argument("--variant", choices=("flat", "split"), action="append")
    parser.add_argument("--deadline", type=int, default=60)
    parser.add_argument("--max-raw-bytes", type=int, default=DEFAULT_MAX_RAW_BYTES)
    args = parser.parse_args(argv)
    if args.algorithm and len(set(args.algorithm)) != len(args.algorithm):
        parser.error("algorithm selections must be unique")
    algorithms = tuple(args.algorithm or DEFAULT_ALGORITHMS)
    if not args.java_home.joinpath("bin/java").is_file() or not args.java_home.joinpath("bin/javac").is_file():
        parser.error("--java-home must contain java and javac")
    if args.output.exists(): parser.error("--output must not already exist; past output cannot prove a new run")
    if not 1 <= args.repetitions <= 3 or not 1 <= args.deadline <= 60 or not 1024 <= args.max_raw_bytes <= 64 * 1024 * 1024:
        parser.error("repetitions must be 1..3, deadline 1..60 seconds, and raw output 1 KiB..64 MiB")
    if not DEPS.is_dir(): parser.error("pinned WALA dependency directory unavailable")
    if args.variant and len(set(args.variant)) != len(args.variant):
        parser.error("variant selections must be unique")
    # Import only after validation: fixtures are independently owned test glue.
    from experiments.callgraph_strategy.fixtures import write_fixture

    args.output.mkdir(parents=True)
    result = {"schema": "jjamtong.callgraph-strategy-run.v1", "status": "INCOMPLETE", "repetitions": args.repetitions,
              "heap": "1g", "deadlineSeconds": args.deadline, "algorithms": list(algorithms),
              "maxRawBytes": args.max_raw_bytes,
              "host": {"platform": platform.platform(), "python": sys.version, "logicalCpuCount": os.cpu_count()},
              "cacheCondition": "fixtures compiled once per variant; OS caches and external load uncontrolled", "runs": [],
              "producerSha256": {"runner": sha256(Path(__file__).resolve()), "metrics": sha256(HERE / "metrics.py"),
                                  "fixtures": sha256(HERE / "fixtures.py")}}
    try:
        result["probeBuild"] = compile_probe(args.java_home, args.output / "probe-classes")
        result["javaVersion"] = subprocess.check_output([str(args.java_home / "bin/java"), "--version"], text=True).splitlines()[0]
        result["jdkSha256"] = {name: sha256(args.java_home / name)
                               for name in ("release", "bin/java", "lib/modules")}
        result["dependencySha256"] = {path.name: sha256(path) for path in sorted(DEPS.glob("*.jar"))}
        variants = args.variant or ["flat", "split"]
        for variant in variants:
            fixture = write_fixture(args.output / "fixtures" / variant, variant)
            compiled = compile_fixture(args.java_home, fixture, args.output / "artifacts" / variant)
            result.setdefault("fixtures", {})[variant] = {"metadata": fixture, "compile": compiled,
                                                           "oracle": fixture["oracle"]}
            for repetition in range(args.repetitions):
                for algorithm in algorithms:
                    raw = args.output / f"raw-{variant}-{algorithm}-{repetition}.json"
                    stderr = raw.with_suffix(".stderr")
                    command = [str(args.java_home / "bin/java"), "-Xmx1g", "-cp", f"{args.output / 'probe-classes'}:{DEPS}/*", "StrategyProbe",
                               "--algorithm", algorithm, "--artifact", compiled["artifact"], "--entrypoint", fixture["entrypoint"],
                               "--include-package", fixture["include_package"], "--max-output-bytes", str(args.max_raw_bytes)]
                    with raw.open("wb") as output, stderr.open("wb") as errors:
                        observation = wait4_measure(command, time.monotonic() + args.deadline, output, errors)
                    observation.update({"variant": variant, "repetition": repetition, "algorithm": algorithm,
                                        "argv": command, "rawGraph": raw.name, "stderr": stderr.name})
                    try:
                        if observation["exitCode"] or observation["timedOut"]: raise ValueError("child nonzero or timed out")
                        payload = valid_probe(raw, args.max_raw_bytes, algorithm)
                        if (payload["algorithm"] != algorithm or payload["entrypoint"] != fixture["entrypoint"]
                                or payload["includePackage"] != fixture["include_package"]
                                or sha256(Path(compiled["artifact"])) != compiled["artifactSha256"]):
                            raise ValueError("probe policy or artifact changed")
                        current_sources = {path.relative_to(fixture["source_root"]).as_posix(): sha256(path)
                                           for path in sorted(Path(fixture["source_root"]).rglob("*.java"))}
                        if current_sources != compiled["sourceSha256"]:
                            raise ValueError("fixture sources changed after compilation")
                        observation["outputSha256"] = sha256(raw)
                        observation["outputBytes"] = raw.stat().st_size
                        observation["metrics"] = evaluate(payload, fixture["oracle"])
                        if observation["metrics"]["evaluation"].startswith("FAILED"):
                            raise ValueError(observation["metrics"]["evaluation"])
                        observation["result"] = "MEASURED"
                    except (OSError, ValueError, json.JSONDecodeError) as error:
                        observation["result"] = "FAILED"
                        observation["failure"] = {"type": type(error).__name__, "message": str(error)}
                    result["runs"].append(observation)
                    (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        if any(run["result"] != "MEASURED" for run in result["runs"]):
            result["status"] = "PARTIAL_FAILURE"
        elif any(run["metrics"]["evaluation"] == "PARTIAL" for run in result["runs"]):
            result["status"] = "PARTIAL_EVALUATION"
        else:
            result["status"] = "COMPLETE"
    except Exception as error:
        result["status"] = "FAILED_PREPARATION"
        result["failure"] = {"type": type(error).__name__, "message": str(error)}
    finally:
        (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0 if result["status"] == "COMPLETE" else 1


if __name__ == "__main__": raise SystemExit(main())
