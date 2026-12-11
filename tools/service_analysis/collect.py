"""Bounded, atomic launcher for the source-only service index."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEPS = REPO / "tools/java-call-analysis/target/dependency"
OUT = REPO / ".local/service-page/compiler"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def provenance_sha256(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _unique_json_object(entries: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(entries)
    if len(result) != len(entries):
        raise ValueError("module layout must not contain duplicate JSON keys")
    return result


def module_layout(path: Path, source: Path) -> dict[str, object]:
    """Read and canonicalize an explicit, symlink-free Java source-root mapping."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"module layout must be readable JSON: {error}") from error
    if not isinstance(raw, dict) or set(raw) != {"schema", "modules"} or raw["schema"] != "jjamtong.source-layout.v1":
        raise ValueError("module layout must contain only schema jjamtong.source-layout.v1 and modules")
    if not isinstance(raw["modules"], list) or not raw["modules"]:
        raise ValueError("module layout requires a non-empty modules list")

    selected: dict[str, list[str]] = {}
    seen_roots: list[Path] = []
    source = source.resolve(strict=True)
    for module in raw["modules"]:
        if not isinstance(module, dict) or set(module) != {"id", "sourceRoots"}:
            raise ValueError("each module layout entry must contain only id and sourceRoots")
        module_id, roots = module["id"], module["sourceRoots"]
        if not isinstance(module_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", module_id) or module_id in {".", ".."}:
            raise ValueError("module layout id is invalid")
        if module_id in selected or not isinstance(roots, list) or not roots:
            raise ValueError("module layout requires unique IDs and non-empty sourceRoots")
        for root in roots:
            if not isinstance(root, str) or "\\" in root or "\0" in root:
                raise ValueError("module layout source roots must be repository-relative POSIX directories")
            parts = root.split("/")
            if any(part in {"", ".", ".."} for part in parts):
                raise ValueError("module layout source roots must not traverse or normalize")
            if ".git" in parts:
                raise ValueError("module layout source roots must not select .git metadata")
            candidate = source
            for part in parts:
                candidate = candidate / part
                if candidate.is_symlink():
                    raise ValueError("module layout source roots must not contain symlinks")
            if not candidate.is_dir():
                raise ValueError("module layout source root must be an existing directory")
            resolved = candidate.resolve(strict=True)
            if not resolved.is_relative_to(source) or any(
                resolved.is_relative_to(other) or other.is_relative_to(resolved) for other in seen_roots
            ):
                raise ValueError("module layout source roots must be inside the source and must not overlap")
            seen_roots.append(resolved)
        selected[module_id] = sorted(roots)
    return {"schema": raw["schema"], "modules": [
        {"id": module_id, "sourceRoots": roots} for module_id, roots in sorted(selected.items())
    ]}


def compile_helper(java_home: Path) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    target, source = OUT / "SourceIndex.class", HERE / "SourceIndex.java"
    if not target.exists() or target.stat().st_mtime < source.stat().st_mtime:
        subprocess.run(
            [str(java_home / "bin/javac"), "-cp", str(DEPS / "*"), "-d", str(OUT), str(source)],
            check=True, timeout=60,
        )
    return OUT


def wait_with_rss(process: subprocess.Popen, deadline: float) -> tuple[int, int]:
    """Reap exactly once with wait4 so the JVM high-water mark belongs to this run."""
    while True:
        pid, status, usage = os.wait4(process.pid, os.WNOHANG)
        if pid:
            process.returncode = os.waitstatus_to_exitcode(status)
            rss = usage.ru_maxrss
            # Darwin returns bytes; Linux and other POSIX hosts conventionally return KiB.
            return process.returncode, rss if sys.platform == "darwin" else rss * 1024
        if time.monotonic() >= deadline:
            process.kill()
            _, status, usage = os.wait4(process.pid, 0)
            process.returncode = os.waitstatus_to_exitcode(status)
            raise TimeoutError
        time.sleep(0.02)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--java-home", required=True, type=Path)
    parser.add_argument("--deadline", type=int, default=120)
    parser.add_argument("--label", default="service")
    parser.add_argument("--module-layout", type=Path, help="explicit jjamtong.source-layout.v1 source-root mapping")
    args = parser.parse_args()
    if args.deadline <= 0:
        parser.error("--deadline must be positive")
    source = args.source.resolve()
    if not source.is_dir() or not (args.java_home / "bin/java").is_file() or not DEPS.is_dir():
        parser.error("source, java-home, or cached JavaParser dependencies unavailable")
    try:
        layout = module_layout(args.module_layout, source) if args.module_layout else None
    except (OSError, ValueError) as error:
        parser.error(str(error))
    try:
        compiler = compile_helper(args.java_home)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"service source compiler failed: {error}", file=sys.stderr)
        return getattr(error, "returncode", 1) or 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    before = time.monotonic()
    fd, name = tempfile.mkstemp(prefix=".jjamtong-service-index-", suffix=".json", dir=args.output.parent)
    os.close(fd)
    temporary = Path(name)
    temporary.unlink()  # SourceIndex requires a non-existent publication target.
    command = [
        str(args.java_home / "bin/java"), "-Xmx2g",
        "-Djava.io.tmpdir=" + str(args.output.parent),
        "-cp", f"{compiler}:{DEPS}/*", "SourceIndex",
        "--source", str(source), "--output", str(temporary), "--label", args.label,
    ]
    if layout is not None:
        command.extend(["--module-layout-json", json.dumps(layout, separators=(",", ":"))])
    try:
        process = subprocess.Popen(command)
        returncode, max_rss = wait_with_rss(process, before + args.deadline)
        if returncode:
            return returncode
        if not temporary.is_file():
            print("service source collection produced no result; no output published", file=sys.stderr)
            return 1
        payload = json.loads(temporary.read_text(encoding="utf-8"))
        elapsed = time.monotonic() - before
        payload["metrics"]["maxRssBytes"] = max_rss
        payload["metrics"]["endToEndSeconds"] = elapsed
        provenance = payload.setdefault("provenance", {})
        provenance["analyzerImplementationSha256"] = sha256(HERE / "SourceIndex.java")
        provenance["launcherImplementationSha256"] = sha256(Path(__file__).resolve())
        provenance["launcherParsePolicy"] = (
            "JVM child reaped with wait4; Darwin RSS bytes, other POSIX RSS KiB normalized"
        )
        if layout is not None:
            provenance["sourceLayoutFingerprintSha256"] = provenance_sha256(layout)
        comparison_identity = {
            key: provenance.get(key) for key in (
                "javaVersion", "parser", "typePolicy", "parsePolicy", "guardPolicy", "snapshotPolicy",
                "analyzerImplementationSha256", "launcherImplementationSha256", "launcherParsePolicy",
                "sourceLayoutFingerprintSha256",
            )
        }
        provenance["comparisonProvenanceFingerprintSha256"] = provenance_sha256(comparison_identity)
        replacement = temporary.with_suffix(".ready")
        replacement.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        os.replace(replacement, args.output)
        print(f"service source collection complete: {elapsed:.3f}s, JVM maxRSS {max_rss} bytes")
        return 0
    except TimeoutError:
        print("service source collection timed out; no output published", file=sys.stderr)
        return 124
    finally:
        temporary.unlink(missing_ok=True)
        temporary.with_suffix(".ready").unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
