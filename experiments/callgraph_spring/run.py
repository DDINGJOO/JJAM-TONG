"""Run a bounded, exact-API-root WALA comparison against synthetic Spring fixtures."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

from experiments.callgraph_strategy.metrics import evaluate
from experiments.callgraph_strategy.run import (
    DEFAULT_MAX_RAW_BYTES, DEPS as WALA_DEPS, compile_probe, deterministic_jar,
    sha256, valid_probe, wait4_measure,
)

HERE = Path(__file__).resolve().parent
ALGORITHMS = ("CHA", "0-1-CFA", "NCFA-1")
REQUIRED_SPRING_JARS = frozenset((
    "commons-logging-1.3.6.jar", "micrometer-commons-1.17.2.jar",
    "micrometer-observation-1.17.2.jar", "spring-aop-7.0.10.jar",
    "spring-beans-7.0.10.jar", "spring-context-7.0.10.jar",
    "spring-core-7.0.10.jar", "spring-expression-7.0.10.jar",
))


def dependency_jars(directory: Path) -> list[Path]:
    """Return precisely the finite, pinned Spring input set or fail before output."""
    if not directory.is_dir():
        raise ValueError("--spring-dependencies must be an existing directory")
    jars = sorted(directory.glob("*.jar"), key=lambda path: path.name)
    names = {path.name for path in jars}
    if names != REQUIRED_SPRING_JARS or len(jars) != len(REQUIRED_SPRING_JARS):
        raise ValueError("--spring-dependencies must contain exactly the required finite Spring JAR set")
    if any(not path.is_file() or path.stat().st_size <= 0 for path in jars):
        raise ValueError("Spring dependency input is missing, non-file, or empty")
    return jars


def compile_fixture(java_home: Path, fixture: dict, destination: Path, dependencies: list[Path]) -> dict:
    sources = sorted(Path(fixture["source_root"]).rglob("*.java"))
    if not sources:
        raise ValueError("fixture generated no Java sources")
    classes = destination / "classes"
    classes.mkdir(parents=True)
    classpath = os.pathsep.join(map(str, dependencies))
    command = [str(java_home / "bin/javac"), "--release", "17", "-g", "-cp", classpath,
               "-d", str(classes), *map(str, sources)]
    started = time.monotonic()
    completed = subprocess.run(command, text=True, capture_output=True, timeout=60, check=False)
    if completed.returncode:
        raise RuntimeError("fixture compilation failed: " + completed.stderr)
    artifact = destination / "fixture.jar"
    deterministic_jar(classes, artifact)
    return {
        "argv": command, "wallSeconds": time.monotonic() - started, "artifact": str(artifact),
        "artifactSha256": sha256(artifact), "artifactBytes": artifact.stat().st_size,
        "sourceSha256": {path.relative_to(fixture["source_root"]).as_posix(): sha256(path) for path in sources},
        "classSha256": {path.relative_to(classes).as_posix(): sha256(path) for path in sorted(classes.rglob("*.class"))},
    }


def exact_selector(root: dict) -> str:
    if not isinstance(root, dict) or not isinstance(root.get("name"), str) or not isinstance(root.get("descriptor"), str):
        raise ValueError("fixture oracle root has no exact JVM selector")
    selector = root["name"] + root["descriptor"]
    if not root["name"] or not root["descriptor"].startswith("("):
        raise ValueError("fixture oracle root selector is malformed")
    return selector


def run_runtime(java_home: Path, classes: Path, dependencies: list[Path], entrypoint: str, oracle: dict) -> dict:
    command = [str(java_home / "bin/java"), "-cp", os.pathsep.join((str(classes), *map(str, dependencies))), entrypoint]
    started = time.monotonic()
    completed = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    stdout, stderr = completed.stdout, completed.stderr
    observed = [line.removeprefix("runtime-positive=") for line in stdout.splitlines() if line.startswith("runtime-positive=")]
    edges = [line.removeprefix("runtime-edge=") for line in stdout.splitlines() if line.startswith("runtime-edge=")]
    def method_key(method):
        return method["class"] + "#" + method["name"] + method["descriptor"]
    expected_edges = {method_key(pair["caller"]) + "->" + method_key(pair["target"])
                      for pair in oracle["runtimePositivePairs"]}
    facts = oracle.get("runtimeFacts")
    expected_proxy = facts.get("jdkProxy") if isinstance(facts, dict) else None
    proxy_line = "jdk-proxy=" + str(expected_proxy).lower()
    proxy_records = [line for line in stdout.splitlines() if line.startswith("jdk-proxy=")]
    if (completed.returncode or not expected_edges or set(edges) != expected_edges
            or len(edges) != len(expected_edges)
            or type(expected_proxy) is not bool or proxy_records != [proxy_line]):
        raise ValueError("synthetic Spring runtime did not provide required positive evidence or runtime facts")
    return {"argv": command, "exitCode": completed.returncode, "stdout": stdout, "stderr": stderr,
            "wallSeconds": time.monotonic() - started,
            "observedCanonicalEdges": edges, "observedRuntimeFacts": {"jdkProxy": expected_proxy},
            "observedPositiveEvents": observed, "expectedPositivePairs": oracle["runtimePositivePairs"],
            "expectedRuntimeFacts": facts}


def assert_unchanged(expected: dict) -> None:
    """Refuse changed inputs instead of attaching old hashes to a new graph."""
    if any(not Path(name).is_file() or sha256(Path(name)) != digest for name, digest in expected.items()):
        raise ValueError("analysis input or producer changed after capture")


def score_pairs(payload: dict, oracle: dict) -> dict:
    static = evaluate(payload, oracle)
    runtime = evaluate(payload, dict(oracle, requiredPairs=oracle["runtimePositivePairs"]))
    for metrics in (static, runtime):
        if metrics["evaluation"].startswith("FAILED"):
            raise ValueError(metrics["evaluation"])
        metrics["knownUniversePrecision"] = None
        metrics["precisionLimit"] = "No independent impossible-pair universe; runtime positives are lower bounds."
    return {"staticRequired": static, "runtimePositive": runtime,
            "scope": "explicit-api-root-no-spring-model"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--spring-dependencies", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--deadline", type=int, default=30)
    parser.add_argument("--max-raw-bytes", type=int, default=DEFAULT_MAX_RAW_BYTES)
    parser.add_argument("--variant", action="append")
    args = parser.parse_args(argv)
    if args.output.exists(): parser.error("--output must not already exist; a fresh directory is required")
    if not 1 <= args.repetitions <= 3 or not 1 <= args.deadline <= 60 or not 1024 <= args.max_raw_bytes <= 64 * 1024 * 1024:
        parser.error("repetitions must be 1..3, deadline 1..60 seconds, and raw output 1 KiB..64 MiB")
    if not args.java_home.joinpath("bin/java").is_file() or not args.java_home.joinpath("bin/javac").is_file():
        parser.error("--java-home must contain java and javac")
    variants = args.variant or ["annotation", "profile_proxy"]
    if len(set(variants)) != len(variants) or any(v not in ("annotation", "profile_proxy") for v in variants):
        parser.error("variants must be unique fixture variants")
    try:
        spring_jars = dependency_jars(args.spring_dependencies)
        if not WALA_DEPS.is_dir(): raise ValueError("cached WALA/Gson dependencies are unavailable")
    except ValueError as error:
        parser.error(str(error))
    from experiments.callgraph_spring.fixtures import build_fixture

    args.output.mkdir(parents=True)
    result = {"schema": "jjamtong.callgraph-spring-run.v1", "status": "INCOMPLETE", "algorithms": list(ALGORITHMS),
              "repetitions": args.repetitions, "heap": "1g", "deadlineSeconds": args.deadline,
              "maxRawBytes": args.max_raw_bytes, "frameworkModel": "NONE", "reflectionPolicy": "NONE",
              "host": {"platform": platform.platform(), "python": sys.version, "logicalCpuCount": os.cpu_count()},
              "runs": [], "producerSha256": {"runner": sha256(Path(__file__)), "strategyProbe": sha256(HERE.parent / "callgraph_strategy/StrategyProbe.java"),
              "fixtures": sha256(HERE / "fixtures.py")}}
    try:
        result["probeBuild"] = compile_probe(args.java_home, args.output / "probe-classes")
        result["javaVersion"] = subprocess.check_output([str(args.java_home / "bin/java"), "--version"], text=True).splitlines()[0]
        result["jdkSha256"] = {name: sha256(args.java_home / name) for name in ("release", "bin/java", "lib/modules")}
        result["springDependencySha256"] = {path.name: sha256(path) for path in spring_jars}
        result["walaDependencySha256"] = {path.name: sha256(path) for path in sorted(WALA_DEPS.glob("*.jar"))}
        stable_inputs = {str(path): sha256(path) for path in [
            Path(__file__), HERE / "fixtures.py", HERE.parent / "callgraph_strategy/StrategyProbe.java",
            HERE.parent / "callgraph_strategy/run.py", HERE.parent / "callgraph_strategy/metrics.py",
            *spring_jars, *sorted(WALA_DEPS.glob("*.jar")),
            *sorted((args.output / "probe-classes").rglob("*.class"))]}
        result["producerSha256"].update({"strategyRunner": sha256(HERE.parent / "callgraph_strategy/run.py"),
                                        "metrics": sha256(HERE.parent / "callgraph_strategy/metrics.py")})
        for variant in variants:
            fixture = build_fixture(args.output / "fixtures" / variant, variant)
            oracle = fixture["oracle"]
            roots = oracle.get("roots")
            if not isinstance(roots, list) or len(roots) != 1: raise ValueError("fixture must declare exactly one exact API root")
            selector = exact_selector(roots[0])
            compiled = compile_fixture(args.java_home, fixture, args.output / "artifacts" / variant, spring_jars)
            runtime = run_runtime(args.java_home, Path(compiled["artifact"]).parent / "classes", spring_jars, fixture["entrypoint"], oracle)
            classpath_parts = [compiled["artifact"], *map(str, spring_jars)]
            classpath = os.pathsep.join(classpath_parts)
            result.setdefault("fixtures", {})[variant] = {"metadata": fixture, "compile": compiled, "oracle": oracle,
                "runtimeEvidence": runtime, "analysisClasspath": classpath_parts,
                "analysisClasspathSha256": [sha256(Path(part)) for part in classpath_parts]}
            fixed = dict(stable_inputs)
            fixed.update({str(path): sha256(path) for path in [Path(compiled["artifact"]),
                         *sorted(Path(fixture["source_root"]).rglob("*.java"))]})
            for repetition in range(args.repetitions):
                for algorithm in ALGORITHMS:
                    raw = args.output / f"raw-{variant}-{algorithm}-{repetition}.json"; stderr = raw.with_suffix(".stderr")
                    command = [str(args.java_home / "bin/java"), "-Xmx1g", "-cp", os.pathsep.join((str(args.output / "probe-classes"), str(WALA_DEPS / "*"))), "StrategyProbe",
                               "--algorithm", algorithm, "--artifact", compiled["artifact"], "--classpath", classpath,
                               "--entrypoint", roots[0]["class"], "--entrypoint-method", selector,
                               "--include-package", fixture["include_package"], "--max-output-bytes", str(args.max_raw_bytes)]
                    assert_unchanged(fixed)
                    with raw.open("wb") as output, stderr.open("wb") as errors:
                        observation = wait4_measure(command, time.monotonic() + args.deadline, output, errors)
                    observation.update({"variant": variant, "repetition": repetition, "algorithm": algorithm, "argv": command,
                                        "rawGraph": raw.name, "stderr": stderr.name, "entrypointMethod": selector})
                    try:
                        if observation["exitCode"] or observation["timedOut"]: raise ValueError("child nonzero or timed out")
                        current_sources = {path.relative_to(fixture["source_root"]).as_posix(): sha256(path)
                                           for path in sorted(Path(fixture["source_root"]).rglob("*.java"))}
                        if current_sources != compiled["sourceSha256"]:
                            raise ValueError("fixture sources changed after compilation")
                        assert_unchanged(fixed)
                        payload = valid_probe(raw, args.max_raw_bytes, algorithm, allow_empty_calls=True)
                        policy = payload.get("entrypointPolicy")
                        if not isinstance(policy, dict) or policy.get("kind") != "exact-method" or policy.get("requestedClass") != roots[0]["class"] or policy.get("requestedSelector") != selector or policy.get("frameworkModel") != "NONE":
                            raise ValueError("probe exact-root policy evidence changed")
                        if (payload.get("entrypoint") != roots[0]["class"]
                                or payload.get("includePackage") != fixture["include_package"]
                                or policy.get("resolvedMethods") != roots):
                            raise ValueError("probe root, scope, or resolved root identity changed")
                        metrics = score_pairs(payload, oracle)
                        observation.update({"result": "MEASURED", "outputSha256": sha256(raw), "outputBytes": raw.stat().st_size, "metrics": metrics})
                    except (OSError, ValueError, json.JSONDecodeError) as error:
                        observation.update({"result": "FAILED", "failure": {"type": type(error).__name__, "message": str(error)}})
                    result["runs"].append(observation)
                    (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        result["status"] = "COMPLETE" if all(run["result"] == "MEASURED" for run in result["runs"]) else "PARTIAL_FAILURE"
    except Exception as error:
        result["status"] = "FAILED_PREPARATION"; result["failure"] = {"type": type(error).__name__, "message": str(error)}
    finally:
        (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0 if result["status"] == "COMPLETE" else 1


if __name__ == "__main__": raise SystemExit(main())
