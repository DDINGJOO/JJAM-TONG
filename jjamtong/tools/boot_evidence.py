"""Index one clean, separately built Spring Boot module without running its code."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from jjamtong.tools.method_evidence.evidence import (build_identity, create_index, file_digest,
                                            IDENTIFIER, save_index)
from jjamtong.tools.module_sources import records, source_files, validate_source_roots

ROOT = Path(__file__).resolve().parents[1]


def git(target, *args):
    return subprocess.run(["git", "-C", str(target), *args], check=True, text=True,
                          capture_output=True, timeout=20).stdout.strip()


def clean_revision(target):
    revision = git(target, "rev-parse", "HEAD")
    if not re.fullmatch("[0-9a-f]{40}", revision) or git(target, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("A clean committed target checkout is required")
    return revision


def _inside(target, path):
    target, path = Path(target).resolve(), Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Artifact must be a regular file")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(target):
        raise ValueError("Artifact must be inside target")
    return resolved


def record_manifest(target, module, build_id, source_roots, artifact_path):
    """Record caller-asserted build inputs after its build; this is not attestation."""
    for value in (module, build_id):
        if not isinstance(value, str) or not IDENTIFIER.fullmatch(value) or value in (".", ".."):
            raise ValueError("Invalid module or build identifier")
    target = Path(target).resolve()
    revision = clean_revision(target)
    artifact = _inside(target, artifact_path)
    roots = [path.relative_to(target).as_posix() for path in validate_source_roots(target, source_roots)]
    remote = git(target, "remote", "get-url", "origin").removesuffix(".git")
    return {"repository": remote, "revision": revision, "build": build_id, "module": module,
            "artifactSha256": file_digest(artifact), "sourceState": "clean",
            "sourceRoots": roots, "sourceFiles": records(target, roots)}


def manifest(target, module, build_id):
    """Recheck caller-supplied build sidecar and current source; not attestation."""
    for value in (module, build_id):
        if not isinstance(value, str) or not IDENTIFIER.fullmatch(value) or value in (".", ".."):
            raise ValueError("Invalid module or build identifier")
    revision = clean_revision(target)
    directory = target / ".local/artifacts" / build_id
    artifact = directory / (module + ".jar")
    sidecar = directory / (module + ".properties")
    values = {}
    for line in sidecar.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        if key in values:
            raise ValueError("Duplicate build sidecar field")
        values[key] = value
    identity = build_identity(values)
    remote = git(target, "remote", "get-url", "origin").removesuffix(".git")
    if (identity["revision"] != revision or identity["module"] != module or
            identity["build"] != build_id or identity["repository"] != remote or
            values.get("sourceState") != "clean" or file_digest(artifact) != identity["artifactSha256"]):
        raise ValueError("Artifact, checkout and build sidecar must match exactly")
    roots = [f"{module}/src/main/java"]
    try:
        source_files = records(target, roots)
    except ValueError as error:
        raise ValueError("Expected regular Java source files") from error
    return {**identity, "sourceState": "clean", "sourceFiles": source_files}, artifact, target / roots[0]


def _explicit_manifest(target, module, build_id, source_roots, artifact_path, build_manifest):
    target = Path(target).resolve()
    artifact = _inside(target, artifact_path)
    try:
        raw = json.loads(Path(build_manifest).read_text())
        identity = build_identity(raw)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("Invalid build manifest") from error
    revision, remote = clean_revision(target), git(target, "remote", "get-url", "origin").removesuffix(".git")
    roots = [path.relative_to(target).as_posix() for path in validate_source_roots(target, source_roots)]
    expected = raw.get("sourceFiles")
    if (identity["module"] != module or identity["build"] != build_id or identity["revision"] != revision
            or identity["repository"].removesuffix(".git") != remote or raw.get("sourceState") != "clean"
            or raw.get("sourceRoots") != roots or not isinstance(expected, list)
            or file_digest(artifact) != identity["artifactSha256"]):
        raise ValueError("Artifact, checkout and build manifest must match exactly")
    actual = records(target, roots)
    if expected != actual:
        raise ValueError("Build manifest source set mismatch")
    return raw, artifact, roots


def _analysis_sources(target, roots):
    """Give the one-root analyzer a temporary package-relative view of exact roots."""
    entries = source_files(target, roots)
    temporary = tempfile.TemporaryDirectory()
    staged = Path(temporary.name)
    for source, relative, _digest, _size in entries:
        destination = staged / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    return temporary, staged


def publish(target, module, build_id, include_package, java_home, run_id, output, *, source_roots=None,
            artifact_path=None, build_manifest=None):
    if not IDENTIFIER.fullmatch(run_id) or not re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+", include_package):
        raise ValueError("Choose an explicit run ID and application package")
    explicit = (source_roots, artifact_path, build_manifest)
    if any(value is not None for value in explicit) and any(value is None for value in explicit):
        raise ValueError("source_roots, artifact_path, and build_manifest must be supplied together")
    if source_roots is None:
        before, artifact, sources = manifest(target, module, build_id)
        roots, cleanup = [sources.relative_to(target).as_posix()], None
    else:
        before, artifact, roots = _explicit_manifest(target, module, build_id, source_roots, artifact_path, build_manifest)
        cleanup, sources = _analysis_sources(target, roots)
    # Exclusive directory: do not overwrite an older successful analysis.
    output.mkdir()
    try:
        metadata = output / "build-manifest.json"
        metadata.write_text(json.dumps(before, indent=2) + "\n")
        analysis = output / "methods.json"
        subprocess.run([sys.executable, str(ROOT / "analyzers/java/analyze.py"),
                        "--java-home", str(java_home), "--source-root", str(sources),
                        "--artifact", str(artifact), "--module", module, "--metadata", str(metadata),
                        "--output", str(analysis), "--include-package", include_package,
                        "--artifact-format", "spring-boot", "--entrypoint-policy", "all-included-methods"],
                       check=True, timeout=70)
        if source_roots is None:
            after, _, _ = manifest(target, module, build_id)
        else:
            after, _, _ = _explicit_manifest(target, module, build_id, source_roots, artifact_path, build_manifest)
        if after != before:
            raise ValueError("Target inputs changed during analysis")
        index = create_index(json.loads(analysis.read_text()), before, artifact, sources, run_id)
        save_index(index, output)
        return index
    except BaseException:
        shutil.rmtree(output)
        raise
    finally:
        if cleanup is not None:
            cleanup.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--module", required=True)
    parser.add_argument("--build-id", required=True)
    parser.add_argument("--include-package", required=True)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    index = publish(args.target.resolve(), args.module, args.build_id, args.include_package,
                    args.java_home, args.run_id, args.output.absolute())
    print(json.dumps({"analysisRunId": index["analysisRunId"], "indexSha256": index["indexSha256"],
                      "buildIdentity": index["buildIdentity"], "methods": len(index["methods"])}))


if __name__ == "__main__":
    main()
