#!/usr/bin/env python3
"""Run local analysis, or use --offline with a separately approved bundle SHA-256.

See --offline --help for the selected JDK, project paths, output and analysis scope.
Offline failures return a JSON status and preserve the previous published file.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import zlib

HERE = Path(__file__).resolve().parent
MAIN = "io.jjamtong.analysis.Main"
TIMEOUT = 60
MAX_OUTPUT = 10 * 1024 * 1024
UNSUPPORTED_INPUT = 4  # Exit status shared with the Java offline entrypoint.
ZIP_UTF8_NAMES = 1 << 11
APPROVAL_SCHEMA = "jjamtong.java-offline-approval.v1"
SHA256 = re.compile(r"[0-9a-f]{64}")
JAR_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\.jar")


class OfflineFailure(Exception):
    def __init__(self, status, reason, exit_code):
        super().__init__(reason)
        self.status, self.exit_code = status, exit_code


def unknown(reason):
    return OfflineFailure("unknown", reason, 3)


def unsupported(reason):
    return OfflineFailure("unsupported", reason, UNSUPPORTED_INPUT)


def rejected(reason):
    return OfflineFailure("rejected", reason, 5)


def failed(reason):
    return OfflineFailure("failed", reason, 1)


class _JsonNumber:
    """A number token supplied by the JSON parser after validation."""

    __slots__ = ("token",)

    def __init__(self, token):
        self.token = token


def load_finite_json(data, *, exact_numbers=False, object_hook=None):
    def reject_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    def finite_float(value):
        number = float(value)  # Range check only when the original token is needed.
        if not math.isfinite(number):
            raise ValueError("JSON number is outside the finite floating-point range")
        return _JsonNumber(value) if exact_numbers else number

    return json.loads(data, parse_int=_JsonNumber if exact_numbers else None,
                      parse_float=finite_float, parse_constant=reject_constant, object_hook=object_hook)


def json_chunks(value, encode):
    if isinstance(value, _JsonNumber):
        # Only the JSON numeric parse hooks create these. Keys and strings use the stdlib encoder.
        yield value.token
    elif isinstance(value, dict):
        yield "{"
        for index, (key, item) in enumerate(value.items()):
            if index:
                yield ","
            yield encode(key)
            yield ":"
            yield from json_chunks(item, encode)
        yield "}"
    elif isinstance(value, list):
        yield "["
        for index, item in enumerate(value):
            if index:
                yield ","
            yield from json_chunks(item, encode)
        yield "]"
    else:
        yield encode(value)


@contextmanager
def directory(path, parent=None):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except NotADirectoryError as error:
        # Some kernels also return ENOTDIR for a symlink opened with these flags.
        if parent is not None:
            mode = os.stat(path, dir_fd=parent, follow_symlinks=False).st_mode
            if not (stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
                raise unsupported(f"input path must be a directory: {path}") from error
        raise
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def input_file(parent, name):
    # Do not follow links or block while opening FIFOs supplied as inputs.
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except IsADirectoryError as error:
        raise unsupported(f"input must be a regular file: {name}") from error
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise unsupported(f"input must be a regular file: {name}")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot_file(parent, parts, destination, limit=None):
    if len(parts) > 1:
        with directory(parts[0], parent) as child:
            snapshot_file(child, parts[1:], destination, limit)
        return
    with input_file(parent, parts[0]) as source, destination.open("xb") as target:
        if limit is None:
            shutil.copyfileobj(source, target)
            return
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            limit -= len(chunk)
            if limit < 0:
                raise unsupported("customer JAR exceeds 256 MiB")
            target.write(chunk)


def snapshot_sources(parent, parts, destination):
    if parts:
        with directory(parts[0], parent) as child:
            return snapshot_sources(child, parts[1:], destination)
    destination.mkdir()
    count = 0
    for name in os.listdir(parent):
        mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
        if stat.S_ISLNK(mode):
            raise rejected("symbolic link in selected source tree")
        if stat.S_ISDIR(mode):
            count += snapshot_sources(parent, (name,), destination / name)
        elif name.endswith(".java"):
            snapshot_file(parent, (name,), destination / name)
            count += 1
    return count


def approval_from(parent, expected):
    if not SHA256.fullmatch(expected or ""):
        raise unknown("separately approved SHA-256 fingerprint is required")
    with input_file(parent, "approval.json") as stream:
        raw = stream.read(1 + 1024 * 1024)
    if len(raw) > 1024 * 1024:
        raise unsupported("approval manifest exceeds 1 MiB")
    if hashlib.sha256(raw).hexdigest() != expected:
        raise rejected("approval manifest fingerprint mismatch")
    try:
        manifest = load_finite_json(raw)
    except (ValueError, RecursionError) as error:
        raise unknown("approval manifest is unreadable") from error
    if not isinstance(manifest, dict) or "schema" not in manifest:
        raise unknown("approval manifest schema is missing")
    if manifest["schema"] != APPROVAL_SCHEMA:
        raise unsupported("approval manifest schema")
    release = manifest.get("release")
    launcher = manifest.get("launcherSha256")
    dependencies = manifest.get("dependencies")
    if (not isinstance(release, str) or not release.strip() or not isinstance(launcher, str)
            or not SHA256.fullmatch(launcher) or not isinstance(dependencies, list) or not dependencies):
        raise unknown("release, launcher fingerprint and dependency list are required")
    jars = [manifest.get("analyzer"), *dependencies]
    for item in jars:
        if (not isinstance(item, dict) or not isinstance(item.get("file"), str)
                or not JAR_NAME.fullmatch(item["file"]) or not isinstance(item.get("sha256"), str)
                or not SHA256.fullmatch(item["sha256"])):
            raise unknown("invalid approved JAR name or fingerprint")
    if len({item["file"].casefold() for item in jars}) != len(jars):
        raise rejected("duplicate name in the approved JAR list")
    return manifest, jars


def approved_classpath(parent, jars, scratch):
    classpath = []
    for item in jars:
        target = scratch / item["file"]
        snapshot_file(parent, (item["file"],), target)
        if file_sha256(target) != item["sha256"]:
            raise rejected(f"approved JAR fingerprint mismatch: {item['file']}")
        with zipfile.ZipFile(target) as archive:
            # The Java class loader must not extend this explicit classpath from JAR metadata.
            for entry in archive.infolist():
                name = entry.filename.upper()
                if name == "META-INF/INDEX.LIST":
                    raise unsupported("approved runtime JAR has a JAR index")
                if name == "META-INF/MANIFEST.MF" and re.search(
                    rb"(?im)^class-path:", archive.read(entry).replace(b"\r", b"\n")
                ):
                    raise unsupported("approved runtime JAR declares a manifest Class-Path")
        classpath.append(str(target))
    return os.pathsep.join(classpath)


def require_plain_jar(path):
    if not zipfile.is_zipfile(path):
        raise unsupported("customer artifact is not a plain JAR")
    try:
        archive = zipfile.ZipFile(path)
    except UnicodeDecodeError as error:
        raise unsupported("invalid customer JAR entry name encoding") from error
    # Use the same entry and decoded class byte limits as AnalysisInput.validatePlain.
    remaining_class_bytes = 32 * 1024 * 1024
    with archive:
        entries = archive.infolist()
        if len(entries) > 20_000:
            raise unsupported("customer JAR has too many entries")
        names = set()
        classes = 0
        for entry in entries:
            try:
                name = entry.orig_filename
                # Java reads JAR names as UTF-8 even when the ZIP UTF-8 flag is clear.
                # Recover the original bytes from zipfile's CP437 decoding in that case.
                if not entry.flag_bits & ZIP_UTF8_NAMES:
                    name = name.encode("cp437").decode("utf-8")
                entry.comment.decode("utf-8")
            except UnicodeDecodeError as error:
                raise unsupported("invalid customer JAR entry name encoding or entry comment encoding") from error
            parts = name.removesuffix("/").split("/")
            if name in names or "\\" in name or "\0" in name or any(part in {"", ".", ".."} for part in parts):
                raise unsupported("unsafe or duplicate customer JAR entry name")
            names.add(name)
            if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise unsupported("customer JAR compression must be stored or deflated")
            if entry.flag_bits & 1:
                raise unsupported("customer JAR must not contain encrypted entries")
            if name.startswith(("BOOT-INF/", "WEB-INF/", "META-INF/versions/")) or name.endswith(".jar"):
                raise unsupported("only a plain, single-release JAR is supported")
            if not name.endswith(".class"):
                continue
            if entry.file_size > min(4 * 1024 * 1024, remaining_class_bytes):
                raise unsupported("customer JAR class data exceeds its size limit")
            try:
                with archive.open(entry) as stream:
                    # Read to EOF so zipfile checks integrity beyond the class header.
                    content = stream.read(entry.file_size + 1)
            except UnicodeDecodeError as error:
                raise unsupported("invalid customer JAR entry name encoding in local class header") from error
            if len(content) != entry.file_size:
                raise unsupported("truncated customer JAR class data")
            if len(content) < 8 or content[:4] != b"\xca\xfe\xba\xbe":
                raise unsupported("invalid customer class header")
            minor = int.from_bytes(content[4:6], "big")
            major = int.from_bytes(content[6:8], "big")
            if not 45 <= major <= 61 or minor == 65_535 or (major >= 56 and minor != 0):
                raise unsupported("customer class must use non-preview Java 17 bytecode or earlier")
            remaining_class_bytes -= len(content)
            classes += 1
        if not classes:
            raise unsupported("customer JAR has no class files")


def read_metadata_object(path):
    def omit_null_fields(fields):
        # Match the v1 Gson publication settings. Null array elements are retained.
        return {key: value for key, value in fields.items() if value is not None}

    try:
        raw = path.read_bytes()
        metadata = load_finite_json(raw.decode("utf-8-sig"), exact_numbers=True, object_hook=omit_null_fields)
    except (ValueError, RecursionError) as error:
        raise unsupported("metadata must be a UTF-8 JSON object with finite numbers") from error
    if not isinstance(metadata, dict):
        raise unsupported("metadata must be a UTF-8 JSON object")
    return metadata, hashlib.sha256(raw).hexdigest()


def relative_parts(path, *, root_allowed=False):
    if path.is_absolute() or (not root_allowed and not path.parts) or ".." in path.parts:
        raise rejected("input paths must stay within --input-root")
    return path.parts


def java_executable(home):
    release = (home / "release").read_text(encoding="utf-8")
    version = re.search(r'^JAVA_VERSION="(\d+)(?:[.+-][^"\n]*)?"$', release, re.M)
    if version is None or version.group(1) not in {"17", "21"}:
        raise unsupported("analysis requires JDK 17 or 21")
    return home / "bin/java"


def resolve_directory(path):
    try:
        resolved = path.resolve(strict=True)
        mode = resolved.stat().st_mode
    except NotADirectoryError as error:
        raise unsupported(f"path must be a directory: {path}") from error
    if not stat.S_ISDIR(mode):
        raise unsupported(f"path must be a directory: {path}")
    return resolved


def directories_overlap(left, right):
    # Filesystem identity includes alternate spellings on case-insensitive volumes.
    return (any(right.samefile(path) for path in (left, *left.parents))
            or any(left.samefile(path) for path in right.parents))


def require_result_destination(output_dir, name):
    try:
        current = os.stat(name, dir_fd=output_dir, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(current.st_mode):
        raise rejected("output destination must be a regular file")
    # A second directory entry for this inode can be an input, bundle or JDK file.
    # Detect that without walking or reading outside the selected inputs.
    if current.st_nlink != 1:
        raise rejected("output destination must not have hard links")


@contextmanager
def publication(output_dir, outputs, name):
    require_result_destination(output_dir, name)
    fd, path = tempfile.mkstemp(prefix=".jjamtong-result-", dir=outputs)
    staged = Path(path).name
    try:
        with os.fdopen(fd, "wb") as output:
            yield output
        require_result_destination(output_dir, name)
        os.replace(staged, name, src_dir_fd=output_dir, dst_dir_fd=output_dir)
    except BaseException:
        os.unlink(staged, dir_fd=output_dir)
        raise


def write_candidate(candidate, output, args, artifact, metadata, metadata_sha256, approval):
    with candidate.open("rb") as source:
        raw = source.read(MAX_OUTPUT + 1)
    if len(raw) > MAX_OUTPUT:
        raise failed("analysis output exceeds 10 MiB")
    result = load_finite_json(raw, exact_numbers=True)
    if (result["schema"] != "jjamtong.methods.v1" or result["module"] != args.module
            or result["status"] != "complete-with-limitations"
            or result["input"]["artifactSha256"] != file_sha256(artifact)
            or result["input"]["metadataInputSha256"] != metadata_sha256
            or not isinstance(result["metadata"], dict)):
        raise failed("invalid v1 analyzer result or input fingerprint mismatch")
    # Gson can parse a long number as a string. Use the verified input snapshot's metadata.
    result["metadata"] = metadata
    tools = result["tools"]
    if set(tools) != {"javaparser", "wala"} or any(
        not isinstance(tool["version"], str) or not tool["version"]
        or not isinstance(tool["methods"], list) or not tool["methods"]
        or not isinstance(tool["calls"], list)
        or not isinstance(tool["unresolved"], list) for tool in tools.values()
    ):
        raise failed("incomplete v1 adapter evidence")
    has_gaps = any(tool["unresolved"] for tool in tools.values())
    if not has_gaps and any(not tool["calls"] for tool in tools.values()):
        raise failed("a v1 adapter produced no included calls or resolution gaps")
    config = {"artifactFormat": "plain", "entrypointPolicy": "main", "module": args.module,
              "entrypoint": args.entrypoint, "scope": result["scope"]}
    config_bytes = json.dumps(config, ensure_ascii=False, allow_nan=False,
                              sort_keys=True, separators=(",", ":")).encode("utf-8")
    result["input"]["configSha256"] = hashlib.sha256(config_bytes).hexdigest()
    result["provenance"]["offlineApproval"] = approval
    result["provenance"]["offlineConfig"] = config

    remaining = MAX_OUTPUT - 1  # Reserve the existing v1 terminal newline.
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for chunk in json_chunks(result, encoder.encode):
        data = chunk.encode("utf-8")
        remaining -= len(data)
        if remaining < 0:
            raise failed("analysis output exceeds 10 MiB")
        output.write(data)
    output.write(b"\n")
    return "partial" if has_gaps else "complete-with-limitations"


def run_offline_java(args, java, classpath, work, source, artifact, metadata, candidate):
    command = [str(java), "-Xmx1g", "-XX:-UsePerfData", "-Dfile.encoding=UTF-8", f"-Djava.io.tmpdir={work}",
               f"-Duser.home={work}", "-cp", classpath, MAIN, "--offline", "--source-root", str(source),
               "--artifact", str(artifact), "--metadata", str(metadata), "--output", str(candidate),
               "--module", args.module, "--include-package", args.include_package, "--entrypoint", args.entrypoint]
    # Only the Java platform namespace is excluded by default in offline mode.
    for package in args.exclude_package or ["java"]:
        command.extend(("--exclude-package", package))
    # Ambient JVM options, agents, dependency caches and PATH do not participate.
    env = {"HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8"}
    try:
        subprocess.run(command, timeout=TIMEOUT, check=True, cwd=work, env=env, stdout=subprocess.DEVNULL)
    except subprocess.CalledProcessError as error:
        if error.returncode == UNSUPPORTED_INPUT:
            raise unsupported("unsupported Java analysis input; see stderr") from error
        raise
    if not candidate.is_file():
        raise failed("Java analysis did not produce a v1 result")


def analyze_offline(args):
    required = (args.java_home, args.input_root, args.source_root, args.artifact, args.metadata,
                args.output_dir, args.output, args.module, args.include_package, args.entrypoint)
    if not all(required):
        raise unknown("JDK, source, artifact, metadata, module, package, entrypoint and output are required")
    if args.artifact_format != "plain" or args.entrypoint_policy != "main":
        raise unsupported("offline analysis supports plain JARs with an explicit main entrypoint")
    if Path(args.output).name != args.output or args.output in {".", ".."}:
        raise rejected("--output must be a filename within --output-dir")
    source = relative_parts(args.source_root, root_allowed=True)
    artifact, metadata = map(relative_parts, (args.artifact, args.metadata))
    inputs = resolve_directory(args.input_root)
    outputs = resolve_directory(args.output_dir)
    java_home = resolve_directory(args.java_home)
    for protected in (inputs, HERE, java_home):
        if directories_overlap(outputs, protected):
            raise rejected("output directory must be separate from input, bundle and JDK directories")
    if os.pathsep in str(outputs):
        raise rejected("output path contains the JVM classpath separator")

    with directory(HERE) as bundle:
        manifest, jars = approval_from(bundle, args.approval_sha256)
        if file_sha256(Path(__file__).resolve()) != manifest["launcherSha256"]:
            raise rejected("launcher fingerprint mismatch")
        java = java_executable(java_home)
        with directory(outputs) as output_dir, publication(output_dir, outputs, args.output) as output:
            with tempfile.TemporaryDirectory(prefix=".jjamtong-", dir=outputs) as work:
                scratch = Path(work)
                classpath = approved_classpath(bundle, jars, scratch)
                customer = scratch / "inputs"
                customer.mkdir()
                source_copy = customer / "sources"
                artifact_copy = customer / "customer.jar"
                metadata_copy = customer / "metadata.json"
                with directory(inputs) as input_dir:
                    if not snapshot_sources(input_dir, source, source_copy):
                        raise unknown("selected source tree contains no Java sources")
                    snapshot_file(input_dir, artifact, artifact_copy, limit=256 * 1024 * 1024)
                    snapshot_file(input_dir, metadata, metadata_copy)
                require_plain_jar(artifact_copy)
                metadata_values, metadata_sha256 = read_metadata_object(metadata_copy)
                candidate = scratch / "candidate.json"
                run_offline_java(args, java, classpath, scratch, source_copy, artifact_copy, metadata_copy, candidate)
                if file_sha256(metadata_copy) != metadata_sha256:
                    raise failed("metadata input changed during analysis")
                approval = {"release": manifest["release"], "manifestSha256": args.approval_sha256,
                            "launcherSha256": manifest["launcherSha256"], "analyzerSha256": jars[0]["sha256"]}
                status = write_candidate(candidate, output, args, artifact_copy, metadata_values,
                                         metadata_sha256, approval)
    return status


def offline_main(cli):
    parser = argparse.ArgumentParser(description="Run approved Java analysis offline", allow_abbrev=False)
    for name in ("java-home", "input-root", "source-root", "artifact", "metadata", "output-dir"):
        parser.add_argument("--" + name, type=Path)
    for name in ("approval-sha256", "output", "module", "include-package", "entrypoint"):
        parser.add_argument("--" + name)
    parser.add_argument("--exclude-package", action="append", default=[])
    parser.add_argument("--artifact-format", default="plain")
    parser.add_argument("--entrypoint-policy", default="main")
    args = parser.parse_args(cli)
    try:
        if os.name != "posix":
            raise unsupported("offline path restrictions require POSIX")
        status = analyze_offline(args)
    except OfflineFailure as error:
        print(json.dumps({"status": error.status, "reason": str(error)}))
        return error.exit_code
    except subprocess.TimeoutExpired:
        print(json.dumps({"status": "failed", "reason": "60-second analysis deadline exceeded"}))
        return 124
    except subprocess.CalledProcessError:
        print(json.dumps({"status": "failed", "reason": "Java analysis failed; see stderr"}))
        return 1
    except FileNotFoundError:
        print(json.dumps({"status": "unknown", "reason": "required approval, input or output path is missing"}))
        return 3
    except (zipfile.BadZipFile, EOFError, NotImplementedError, zlib.error):
        print(json.dumps({"status": "unsupported", "reason": "unsupported JAR archive"}))
        return UNSUPPORTED_INPUT
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        print(json.dumps({"status": "failed", "reason": str(error)}))
        return 1
    print(json.dumps({"status": status, "output": args.output}))
    return 0


def main():
    if sys.argv[1:2] == ["--offline"]:
        return offline_main(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--java-home", type=Path, required=True)
    args, cli = parser.parse_known_args()
    jar = HERE / "target/java-call-analysis-0.1.0.jar"
    if not jar.is_file():
        parser.error("build the tool first with build.py")
    # JVM has no target-agent or application classpath; it only reads the supplied files.
    classpath = f"{jar}:{HERE / 'target/dependency/*'}"
    try:
        # The parent owns scratch space so JVM timeout/kill cannot leak extracted JARs.
        with tempfile.TemporaryDirectory(prefix="jjamtong-analysis-run-") as scratch:
            subprocess.run([str(args.java_home / "bin/java"), "-Xmx1g", "-Djava.io.tmpdir=" + scratch,
                            "-cp", classpath, MAIN, *cli], timeout=TIMEOUT, check=True)
    except subprocess.TimeoutExpired:
        print("analysis failed: 60-second deadline exceeded; no new success result published", file=sys.stderr)
        return 124
    except subprocess.CalledProcessError as failure:
        return failure.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
