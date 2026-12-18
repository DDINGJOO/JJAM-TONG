"""Compare token retention on fixed synthetic source; never run target code.

The tokens-off variant is a diagnostic with missing source positions, not a
candidate production configuration. Compilation is excluded from measured time.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
DEPS = REPO / "jjamtong/analyzers/java/target/dependency"


def fixture(root, target):
    package = root / "src/main/java/synthetic/scale"
    package.mkdir(parents=True)
    count = lines_count = 0
    while lines_count < target:
        lines = ["package synthetic.scale;", f"final class Segment{count:04d} {{"]
        for method in range(20):
            lines += [f"  static int step{method}(int value) {{", "    int result = value;"]
            lines += [f"    result = (result ^ {1 + count * 1000 + method * 43 + step}) + (result >>> 1);"
                      for step in range(42)]
            lines += [f"    return step{method + 1}(result);" if method < 19 else "    return result;", "  }"]
        lines += ["}"]
        (package / f"Segment{count:04d}.java").write_text("\n".join(lines) + "\n", encoding="utf-8")
        lines_count += len(lines)
        count += 1
    paths = sorted(root.rglob("*.java"))
    hashes = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    return {"targetLines": target, "actualLines": lines_count, "sourceFiles": len(paths),
            "sourceBytes": sum(p.stat().st_size for p in paths), "fileSha256": hashes}


def measured(command, deadline, error_file):
    started = time.monotonic()
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=error_file)
    try:
        while True:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                process.returncode = os.waitstatus_to_exitcode(status)
                rss = usage.ru_maxrss
                return {"exitCode": process.returncode, "wallSeconds": time.monotonic() - started,
                        "cpuSeconds": usage.ru_utime + usage.ru_stime,
                        "maxRssBytes": rss if sys.platform == "darwin" else rss * 1024}
            if time.monotonic() - started >= deadline:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sizes", type=int, nargs="+", default=[10000, 100000, 300000])
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--deadline", type=int, default=120)
    args = parser.parse_args()
    if (not 1 <= args.repetitions <= 5 or not 1 <= len(args.sizes) <= 4
            or len(set(args.sizes)) != len(args.sizes)
            or any(not 1 <= size <= 400000 for size in args.sizes)
            or not 1 <= args.deadline <= 180):
        parser.error("bounded unique sizes, repetitions and deadline required")
    args.output.mkdir(parents=True, exist_ok=False)
    original = (REPO / "jjamtong/tools/service_analysis/SourceIndex.java").read_text(encoding="utf-8")
    marker = ".setStoreTokens(true)"
    if original.count(marker) != 1:
        raise ValueError("expected one explicit token-retention setting")
    variants = {}
    for name, content in (("retained", original), ("tokens-off-diagnostic", original.replace(marker, ".setStoreTokens(false)"))):
        directory = args.output / name
        directory.mkdir()
        source = directory / "SourceIndex.java"
        source.write_text(content, encoding="utf-8")
        subprocess.run([str(args.java_home / "bin/javac"), "-cp", str(DEPS / "*"),
                        "-d", str(directory), str(source)], check=True, timeout=60)
        variants[name] = {"directory": directory, "implementationSha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    result = {"schema": "jjamtong.source-token-cost.v1", "heap": "2g", "repetitions": args.repetitions,
              "cacheCondition": "source files generated and hashed immediately before measurements; OS caches uncontrolled",
              "compileIncluded": False, "targetCodeExecuted": False,
              "javaVersion": subprocess.check_output([str(args.java_home / "bin/java"), "--version"], text=True),
              "platform": sys.platform, "variants": {k: v["implementationSha256"] for k, v in variants.items()},
              "inputs": [], "runs": []}
    for size in args.sizes:
        root = args.output / f"sources-{size}"
        result["inputs"].append(fixture(root, size))
        for repeat in range(args.repetitions):
            order = list(variants) if repeat % 2 == 0 else list(reversed(variants))
            for name in order:
                output = args.output / f"{size}-{repeat}-{name}.json"
                command = [str(args.java_home / "bin/java"), "-Xmx2g", "-cp",
                           f"{variants[name]['directory']}:{DEPS}/*", "SourceIndex", "--source", str(root),
                           "--output", str(output), "--label", "synthetic-token-cost"]
                # A shell is not involved, and a file avoids a child stderr pipe deadlock.
                with (output.with_suffix(".stderr")).open("wb") as error_file:
                    # measured owns the exact child wait4; command stderr is a file descriptor.
                    observation = measured(command, args.deadline, error_file)
                observation.update({"targetLines": size, "repeat": repeat, "variant": name,
                                    "outputBytes": output.stat().st_size if output.is_file() else None,
                                    "stderrFile": output.with_suffix(".stderr").name})
                if observation["exitCode"] != 0:
                    observation["result"] = "CHILD_FAILED"
                elif not output.is_file():
                    observation["result"] = "OUTPUT_MISSING"
                elif output.stat().st_size > 64 * 1024 * 1024:
                    observation["result"] = "OUTPUT_READ_BUDGET_EXCEEDED"
                else:
                    try:
                        snapshot = json.loads(output.read_text(encoding="utf-8"))
                        observation["metrics"] = snapshot["metrics"]
                        observation["sourceSha256"] = snapshot["service"]["sourceSha256"]
                        observation["positionedMethodCount"] = sum(m["line"] > 0 for m in snapshot["methods"])
                        observation["result"] = "MEASURED"
                    except (ValueError, KeyError, TypeError, OSError) as error:
                        observation["result"] = "OUTPUT_INVALID"
                        observation["errorType"] = type(error).__name__
                result["runs"].append(observation)
                (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                print(json.dumps({k: v for k, v in observation.items() if k != "metrics"}), flush=True)
    return int(any(run["result"] != "MEASURED" for run in result["runs"]))


if __name__ == "__main__":
    raise SystemExit(main())
