"""Bounded, atomic launcher for the source-only service index."""
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
import stat
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Optional

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEPS = REPO / "analyzers/java/target/dependency"
OUT = REPO.parent / ".local/service-page/compiler"
EXCLUDED_PARTS = frozenset((".git", "build", ".gradle", "node_modules"))
DEFAULT_MAX_SOURCE_FILES = 20_000
DEFAULT_MAX_SOURCE_FILE_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_SOURCE_BYTES = 128 * 1024 * 1024
DEFAULT_MAX_OUTPUT_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class CollectionBudgets:
    max_source_files: int
    max_source_file_bytes: int
    max_source_bytes: int
    max_output_bytes: int

    @classmethod
    def defaults(cls) -> "CollectionBudgets":
        return cls(DEFAULT_MAX_SOURCE_FILES, DEFAULT_MAX_SOURCE_FILE_BYTES,
                   DEFAULT_MAX_SOURCE_BYTES, DEFAULT_MAX_OUTPUT_BYTES)

    def provenance(self) -> dict[str, int]:
        return {
            "maxSelectedSourceFiles": self.max_source_files,
            "maxSelectedSourceFileBytes": self.max_source_file_bytes,
            "maxSelectedSourceBytes": self.max_source_bytes,
            "maxSerializedOutputBytes": self.max_output_bytes,
        }


@dataclass(frozen=True)
class SourceInput:
    relative: str
    bytes: int
    sha256: str


@dataclass(frozen=True)
class SourceManifest:
    entries: tuple[SourceInput, ...]
    total_bytes: int

    def fingerprint(self) -> str:
        """Return a path-independent identity for the bytes given to the analyzer."""
        return provenance_sha256({
            "entries": [{"relative": entry.relative, "bytes": entry.bytes, "sha256": entry.sha256}
                        for entry in self.entries],
            "totalBytes": self.total_bytes,
        })


@dataclass(frozen=True)
class GitIdentity:
    revision: str
    dirty: bool
    remote: str


def git_identity(source: Path) -> GitIdentity:
    """Read original-source Git metadata without treating command errors as provenance."""
    def run(*arguments: str) -> Optional[bytes]:
        try:
            completed = subprocess.run(
                ("git", "-C", str(source), *arguments), capture_output=True,
                timeout=3, check=False,
            )
        # Focused launcher tests replace Popen with a JVM-only fake; that fake
        # intentionally cannot execute this independent Git probe.
        except (OSError, subprocess.TimeoutExpired, TypeError, AttributeError):
            return None
        return completed.stdout if completed.returncode == 0 else None

    if (run("rev-parse", "--is-inside-work-tree") or b"").strip() != b"true":
        return GitIdentity("unknown", True, "")
    revision = run("rev-parse", "HEAD")
    status = run("status", "--porcelain", "--untracked-files=all")
    if revision is None or status is None:
        return GitIdentity("unknown", True, "")
    # Only the origin is UTF-8. A dirty tree can contain arbitrary filename bytes.
    raw = run("config", "--null", "--get", "remote.origin.url")
    try:
        origin = raw[:-1].decode("utf-8") if raw and raw.endswith(b"\0") else ""
    except UnicodeDecodeError:
        origin = ""
    return GitIdentity(revision.strip().decode("ascii"), bool(status), origin)


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive integer") from error
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _legacy_source_roots(source: Path) -> list[Path]:
    """Match SourceIndex's conservative src/main/java discovery without following links."""
    roots: list[Path] = []
    for directory, dirs, _files in os.walk(source, topdown=True, followlinks=False, onerror=_traversal_failed):
        current = Path(directory)
        retained: list[str] = []
        for name in dirs:
            candidate = current / name
            if candidate.is_symlink():
                continue
            if name not in EXCLUDED_PARTS:
                retained.append(name)
        dirs[:] = retained
        if current.parts[-3:] == ("src", "main", "java") and not current.is_symlink():
            roots.append(current)
    return sorted(roots)


def _traversal_failed(error: OSError) -> None:
    raise ValueError("selected source traversal unavailable") from error


def _selected_roots(source: Path, layout: Optional[dict[str, object]]) -> list[Path]:
    if layout is None:
        return _legacy_source_roots(source)
    return [source.joinpath(*root.split("/"))
            for module in layout["modules"] for root in module["sourceRoots"]]


def selected_source_inputs(source: Path, layout: Optional[dict[str, object]],
                           budgets: CollectionBudgets, *, include_all_selected_java=False) -> SourceManifest:
    """Bounded preflight for exactly the roots SourceIndex will walk.

    Explicit full-root collection excludes only Git metadata directories.
    SourceIndex still checks the exact captured bytes in its own snapshot.
    """
    entries: list[SourceInput] = []
    total = 0
    for root in _selected_roots(source, layout):
        for directory, dirs, files in os.walk(root, topdown=True, followlinks=False, onerror=_traversal_failed):
            current = Path(directory)
            if current.is_symlink():
                raise ValueError(f"selected source symlink unavailable: {current.relative_to(source).as_posix()}")
            retained: list[str] = []
            for name in dirs:
                child = current / name
                if child.is_symlink():
                    if layout is None:
                        continue
                    raise ValueError(f"selected source symlink unavailable: {child.relative_to(source).as_posix()}")
                if name != ".git" and (include_all_selected_java or name not in EXCLUDED_PARTS):
                    retained.append(name)
            dirs[:] = retained
            for name in files:
                path = current / name
                if path.is_symlink():
                    if layout is None:
                        continue
                    raise ValueError(f"selected source symlink unavailable: {path.relative_to(source).as_posix()}")
                if not name.endswith(".java"):
                    continue
                try:
                    metadata = path.stat()
                except OSError as error:
                    raise ValueError(f"selected source input unavailable: {path.relative_to(source).as_posix()}") from error
                if not stat.S_ISREG(metadata.st_mode):
                    continue
                size = metadata.st_size
                if size > budgets.max_source_file_bytes:
                    raise ValueError("source file bytes exceeds configured budget")
                total += size
                if total > budgets.max_source_bytes:
                    raise ValueError("selected source bytes exceeds configured budget")
                entries.append(SourceInput(path.relative_to(source).as_posix(), size, sha256(path)))
                if len(entries) > budgets.max_source_files:
                    raise ValueError("selected source file count exceeds configured budget")
    entries.sort(key=lambda entry: entry.relative)
    return SourceManifest(tuple(entries), total)


def _same_source_manifest(before: SourceManifest, after: SourceManifest) -> bool:
    return before == after


def capture_selected_source_inputs(
    source: Path, manifest: SourceManifest, destination: Path,
    source_roots: tuple[Path, ...] = (),
) -> SourceManifest:
    """Copy selected bytes into a private staging tree before launching Java.

    The caller passes only this directory to SourceIndex.  A source tree changing
    after capture therefore cannot alter a successful analysis or its published
    fingerprint.  This is byte capture, not a Git revision or OS sandbox.
    """
    destination.mkdir(mode=0o700, exist_ok=True)
    # Empty selected roots still belong to the layout. Preserve them so the JVM
    # can distinguish an empty module from a populated module's optional root.
    for root in source_roots:
        (destination / root.relative_to(source)).mkdir(parents=True, exist_ok=True)
    captured: list[SourceInput] = []
    for entry in manifest.entries:
        source_path = source / entry.relative
        try:
            data = source_path.read_bytes()
        except OSError as error:
            raise ValueError(f"selected source input unavailable: {entry.relative}") from error
        if len(data) != entry.bytes:
            raise ValueError("selected source input changed while being captured")
        target = destination / entry.relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        captured.append(SourceInput(entry.relative, len(data), hashlib.sha256(data).hexdigest()))
    captured_manifest = SourceManifest(tuple(captured), sum(item.bytes for item in captured))
    if len(captured_manifest.entries) != len(manifest.entries) or captured_manifest.total_bytes != manifest.total_bytes:
        raise ValueError("selected source input changed while being captured")
    return captured_manifest


def read_limited(path: Path, limit: int, description: str) -> bytes:
    try:
        size = path.stat().st_size
    except OSError as error:
        raise ValueError(f"{description} unavailable") from error
    if size > limit:
        raise ValueError(f"{description} bytes exceeds configured budget")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{description} bytes exceeds configured budget")
    return data


def terminate_and_reap(process: Optional[subprocess.Popen]) -> None:
    """Best-effort cleanup for launch/wait failures; normal waits reap via wait4."""
    if process is None or getattr(process, "returncode", None) is not None:
        return
    try:
        process.kill()
    except (OSError, ProcessLookupError):
        pass
    try:
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired, ChildProcessError):
        pass


def classpath_inputs(paths: list[Path]) -> list[tuple[Path, int, str]]:
    if len(paths) > 8:
        raise ValueError("at most 8 explicit dependency JARs are allowed")
    result, total = [], 0
    for path in paths:
        if path.is_symlink() or path.suffix != ".jar" or not path.is_file():
            raise ValueError("classpath inputs must be explicit regular .jar files")
        resolved = path.resolve(strict=True)
        size = resolved.stat().st_size
        total += size
        if size > 32 * 1024 * 1024 or total > 64 * 1024 * 1024:
            raise ValueError("explicit dependency JAR input exceeds the collection budget")
        item = (resolved, size, sha256(resolved))
        if item[0] in {existing[0] for existing in result}:
            raise ValueError("duplicate explicit dependency JAR")
        result.append(item)
    return result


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
    parser.add_argument("--module-layout", type=Path,
                        help="explicit jjamtong.source-layout.v1 source-root mapping")
    parser.add_argument("--include-all-selected-java", action="store_true",
                        help="include Java files under every directory in explicitly selected roots")
    parser.add_argument("--classpath-jar", action="append", default=[], type=Path,
                        help="exact synthetic dependency JAR; never auto-discovered")
    parser.add_argument("--max-source-files", type=positive_int, default=DEFAULT_MAX_SOURCE_FILES,
                        help="positive maximum selected Java source files (default: %(default)s)")
    parser.add_argument("--max-source-file-bytes", type=positive_int, default=DEFAULT_MAX_SOURCE_FILE_BYTES,
                        help="positive maximum bytes per selected Java source file (default: %(default)s)")
    parser.add_argument("--max-source-bytes", type=positive_int, default=DEFAULT_MAX_SOURCE_BYTES,
                        help="positive maximum total selected Java source bytes (default: %(default)s)")
    parser.add_argument("--max-output-bytes", type=positive_int, default=DEFAULT_MAX_OUTPUT_BYTES,
                        help="positive maximum serialized collector output bytes (default: %(default)s)")
    args = parser.parse_args()
    if args.deadline <= 0:
        parser.error("--deadline must be positive")
    if args.include_all_selected_java and not args.module_layout:
        parser.error("--include-all-selected-java requires --module-layout")
    source = args.source.resolve()
    if not source.is_dir() or not (args.java_home / "bin/java").is_file() or not DEPS.is_dir():
        parser.error("source, java-home, or cached JavaParser dependencies unavailable")
    budgets = CollectionBudgets(args.max_source_files, args.max_source_file_bytes,
                                args.max_source_bytes, args.max_output_bytes)
    try:
        classpath = classpath_inputs(args.classpath_jar)
        layout = module_layout(args.module_layout, source) if args.module_layout else None
        source_roots = tuple(_selected_roots(source, layout))
        source_manifest = selected_source_inputs(source, layout, budgets,
                                                 include_all_selected_java=layout is not None)
        source_git = git_identity(source)
    except ValueError as error:
        print(f"service source collection rejected input; no output published: {error}", file=sys.stderr)
        return 1
    try:
        compiler = compile_helper(args.java_home)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"service source compiler failed: {error}", file=sys.stderr)
        return getattr(error, "returncode", 1) or 1
    temporary: Optional[Path] = None
    replacement: Optional[Path] = None
    capture: Optional[Path] = None
    process: Optional[subprocess.Popen] = None
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        capture = Path(tempfile.mkdtemp(prefix=".jjamtong-service-input-", dir=args.output.parent))
        source_manifest = capture_selected_source_inputs(source, source_manifest, capture, source_roots)
        before = time.monotonic()
        fd, name = tempfile.mkstemp(prefix=".jjamtong-service-index-", suffix=".json", dir=args.output.parent)
        os.close(fd)
        temporary = Path(name)
        temporary.unlink()  # SourceIndex requires a non-existent publication target.
        command = [
            str(args.java_home / "bin/java"), "-Xmx2g",
            "-Djava.io.tmpdir=" + str(args.output.parent),
            "-cp", f"{compiler}:{DEPS}/*", "SourceIndex",
            "--source", str(capture), "--output", str(temporary), "--label", args.label,
            "--git-root", str(source),
            "--max-output-bytes", str(budgets.max_output_bytes),
        ]
        if classpath:
            command.extend(["--classpath-json", json.dumps([str(item[0]) for item in classpath])])
        if layout:
            command.extend(["--module-layout-json", json.dumps(layout, separators=(",", ":"))])
        if args.include_all_selected_java:
            command.extend(["--include-all-selected-java", "true"])
        process = subprocess.Popen(command)
        returncode, max_rss = wait_with_rss(process, before + args.deadline)
        if returncode:
            return returncode
        if not temporary.is_file():
            print("service source collection produced no result; no output published", file=sys.stderr)
            return 1
        if source_git != git_identity(source):
            print("original source Git identity changed during collection; no output published", file=sys.stderr)
            return 1
        payload = json.loads(read_limited(temporary, budgets.max_output_bytes, "serialized output").decode("utf-8"))
        if layout is not None and payload["metrics"]["sourceFiles"] != len(source_manifest.entries):
            raise ValueError("analyzer did not consume all captured Java inputs")
        elapsed = time.monotonic() - before
        payload["metrics"]["maxRssBytes"] = max_rss
        payload["metrics"]["endToEndSeconds"] = elapsed
        provenance = payload.setdefault("provenance", {})
        provenance["analyzerImplementationSha256"] = sha256(HERE / "SourceIndex.java")
        provenance["launcherImplementationSha256"] = sha256(Path(__file__).resolve())
        provenance["launcherParsePolicy"] = (
            "JVM child reaped with wait4; Darwin RSS bytes, other POSIX RSS KiB normalized"
        )
        provenance["collectionBudgets"] = budgets.provenance()
        provenance["inputCapture"] = {
            "mode": "PRIVATE_STAGED_SELECTED_JAVA_V1",
            "digestAlgorithm": "SHA-256",
            "entryCount": len(source_manifest.entries),
            "totalBytes": source_manifest.total_bytes,
            "manifestSha256": source_manifest.fingerprint(),
        }
        provenance["launcherBudgetPolicy"] = (
            "launcher copies selected Java bytes into a private staging tree before Java runs and publishes "
            "its SHA-256 manifest identity; "
            "Java UTF-8 serialization enforces the output byte budget while writing; "
            "SourceIndex separately verifies exact captured-source hashes. This is not OS resource isolation, "
            "and -Xmx2g is a JVM heap setting, not an RSS limit."
        )
        classpath_identity = sorted(
            ({"kind": item["kind"], "sha256": item["sha256"], "bytes": item["bytes"]}
             for item in provenance.get("classpathInputs", [])),
            key=lambda item: (item["kind"], item["sha256"], item["bytes"]),
        )
        provenance["classpathContentFingerprintSha256"] = provenance_sha256(classpath_identity)
        if layout:
            provenance["sourceLayout"] = layout
            provenance["sourceLayoutFingerprintSha256"] = provenance_sha256(layout)
        comparison_identity = {
            key: provenance.get(key) for key in (
                "javaVersion", "parser", "typePolicy", "parsePolicy", "guardPolicy", "snapshotPolicy",
                "analyzerImplementationSha256", "launcherImplementationSha256", "launcherParsePolicy",
                "classpathContentFingerprintSha256",
                "sourceLayoutFingerprintSha256",
                "collectionBudgets",
                "inputCapture",
            )
        }
        provenance["comparisonProvenanceFingerprintSha256"] = provenance_sha256(comparison_identity)
        replacement = temporary.with_suffix(".ready")
        serialized = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(serialized) > budgets.max_output_bytes:
            raise ValueError("serialized output bytes exceeds configured budget")
        replacement.write_bytes(serialized)
        if classpath != classpath_inputs([item[0] for item in classpath]):
            print("explicit dependency JAR changed during collection; no output published", file=sys.stderr)
            return 1
        os.replace(replacement, args.output)
        print(f"service source collection complete: {elapsed:.3f}s, JVM maxRSS {max_rss} bytes")
        return 0
    except TimeoutError:
        terminate_and_reap(process)
        print("service source collection timed out; no output published", file=sys.stderr)
        return 124
    except ValueError as error:
        terminate_and_reap(process)
        print(f"service source collection rejected input; no output published: {error}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError) as error:
        terminate_and_reap(process)
        print(f"service source collection failed; no output published: {error}", file=sys.stderr)
        return 1
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if replacement is not None:
            replacement.unlink(missing_ok=True)
        if capture is not None:
            for path in sorted(capture.rglob("*"), reverse=True):
                if path.is_file():
                    path.unlink(missing_ok=True)
                elif path.is_dir():
                    path.rmdir()
            capture.rmdir()


if __name__ == "__main__":
    raise SystemExit(main())
