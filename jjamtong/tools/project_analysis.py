"""Analyze an explicitly mapped Java project without executing its build scripts.

The caller supplies its checkout, source layout and optional existing build evidence.
No repository, branch, service name, application endpoint or deployment is assumed.
"""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from jjamtong.tools.method_evidence.evidence import IDENTIFIER, digest

SCHEMA = "jjamtong.project-analysis.v1"
MAX_CONFIG_BYTES = 64 * 1024
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field: " + key)
        result[key] = value
    return result


def _read_json(path, maximum=MAX_CONFIG_BYTES):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Expected bounded regular JSON input")
    return json.loads(path.read_text(), object_pairs_hook=_object)


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value) or value in (".", ".."):
        raise ValueError("Invalid logical identifier")
    return value


def _directory(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("An explicit absolute directory is required")
    path = Path(value)
    if any(part.is_symlink() for part in (path, *path.parents)) or not path.is_dir():
        raise ValueError("Directory is missing or crosses a symlink")
    return path


def _relative(root, value):
    if (not isinstance(value, str) or not value or "\\" in value
            or PurePosixPath(value).is_absolute() or ".." in PurePosixPath(value).parts
            or value != PurePosixPath(value).as_posix() or value == "."):
        raise ValueError("Expected a canonical repository-relative path")
    path = root / value
    cursor = path
    while cursor != root:
        if cursor.is_symlink():
            raise ValueError("Project paths cannot cross symlinks")
        cursor = cursor.parent
    return path


def _classpath_jars(project):
    """Validate caller-supplied dependency inputs with the collector's limits."""
    from jjamtong.tools.service_analysis.collect import classpath_inputs
    entries = project.get("classpathJars", [])
    if not isinstance(entries, list):
        raise ValueError("classpathJars must be a list of repository-relative paths")
    return classpath_inputs([_relative(Path(project["sourceRoot"]), entry) for entry in entries])


def load_project(path):
    return _validate_project(_read_json(path))


def _validate_project(value):
    required = {"schema", "sourceRoot", "javaHome", "tenant", "modules"}
    if (not isinstance(value, dict) or not required <= set(value)
            or set(value) - required - {"label", "classpathJars"} or value.get("schema") != SCHEMA):
        raise ValueError("Unsupported project configuration")
    root = _directory(value["sourceRoot"])
    _directory(value["javaHome"])
    _identifier(value["tenant"])
    if "label" in value and (not isinstance(value["label"], str) or not value["label"].strip()):
        raise ValueError("Project label must be nonempty")
    modules = value["modules"]
    if not isinstance(modules, list) or not 1 <= len(modules) <= 128:
        raise ValueError("Project must map 1..128 modules")
    ids, roots = set(), []
    for module in modules:
        if (not isinstance(module, dict) or not {"id", "sourceRoots"} <= set(module)
                or set(module) - {"id", "sourceRoots", "artifact", "buildManifest", "includePackage"}):
            raise ValueError("Invalid project module")
        name = _identifier(module["id"])
        if name in ids:
            raise ValueError("Duplicate logical module")
        ids.add(name)
        selected = module["sourceRoots"]
        if not isinstance(selected, list) or not 1 <= len(selected) <= 32:
            raise ValueError("Module must map 1..32 source roots")
        for relative in selected:
            source = _relative(root, relative)
            if not source.is_dir():
                raise ValueError("Mapped source root is unavailable")
            if any(source == prior or source.is_relative_to(prior) or prior.is_relative_to(source) for prior in roots):
                raise ValueError("Duplicate or overlapping mapped source roots")
            roots.append(source)
        artifact_fields = {"artifact", "buildManifest", "includePackage"}
        present = artifact_fields & set(module)
        if present and present != artifact_fields:
            raise ValueError("Artifact, buildManifest and includePackage must be supplied together")
        if present:
            _relative(root, module["artifact"])
            _relative(root, module["buildManifest"])
            package = module["includePackage"]
            if (not isinstance(package, str) or not package
                    or any(not part.isidentifier() for part in package.split("."))):
                raise ValueError("Explicit application package required")
    if len(roots) > 256:
        raise ValueError("Project source-root budget exceeded")
    _classpath_jars(value)
    return value


def source_layout(project):
    return {"schema": "jjamtong.source-layout.v1", "modules": [
        {"id": module["id"], "sourceRoots": module["sourceRoots"]}
        for module in project["modules"]]}


def _write(path, value):
    with Path(path).open("x") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def record_build(project_file, module_id, build_id, output=None):
    from jjamtong.tools.boot_evidence import record_manifest
    project = load_project(project_file)
    module = next((item for item in project["modules"] if item["id"] == module_id), None)
    if module is None or "artifact" not in module:
        raise ValueError("Select a module with explicit build inputs")
    root = Path(project["sourceRoot"])
    destination = Path(output) if output else root / module["buildManifest"]
    if destination.exists() or destination.is_symlink():
        raise ValueError("Build record is immutable; choose a new output")
    result = record_manifest(root, module_id, _identifier(build_id), module["sourceRoots"], root / module["artifact"])
    _write(destination, result)
    return {"manifest": str(destination), "buildIdentity": {key: result[key] for key in
            ("repository", "revision", "build", "module", "artifactSha256")},
            "assurance": "Caller-recorded source/artifact correspondence; not build attestation"}


def collect_project(project_file, output, run_id, runtime_module=None, publish_index=False, baseline=None,
                    *, gradle_evidence=None):
    project = load_project(project_file)
    evidence = _read_gradle_evidence(gradle_evidence) if gradle_evidence is not None else None
    return _collect(project, output, run_id, runtime_module, publish_index, baseline, evidence)


def _read_gradle_evidence(path):
    document = _read_json(path, MAX_SNAPSHOT_BYTES)
    if not isinstance(document, dict):
        raise ValueError("Unsupported Gradle source evidence")
    return document


def collect_gradle(gradle_evidence, checkout, java_home, tenant, output, run_id, baseline=None, *, delivery=None):
    from jjamtong.tools.build_inventory.gradle_source_evidence import selected_layout

    evidence = _read_gradle_evidence(gradle_evidence)
    root = _directory(str(checkout))
    layout = selected_layout(evidence, root)
    project = _validate_project({
        "schema": SCHEMA, "sourceRoot": str(root), "javaHome": str(java_home),
        "tenant": tenant, "modules": layout["modules"],
    })
    return _collect(project, output, run_id, None, False, baseline, evidence, gradle_delivery=delivery)


def _collect(project, output, run_id, runtime_module, publish_index, baseline, gradle_evidence, *, gradle_delivery=None):
    classpath = _classpath_jars(project)
    run_id = _identifier(run_id)
    artifact_modules = [module for module in project["modules"] if "artifact" in module]
    if runtime_module is not None:
        selected = next((item for item in artifact_modules if item["id"] == runtime_module), None)
        if selected is None:
            raise ValueError("Runtime module has no explicit build inputs")
    elif len(artifact_modules) > 1:
        raise ValueError("Select --runtime-module explicitly for multiple build artifacts")
    else:
        selected = artifact_modules[0] if artifact_modules else None
    if publish_index and selected is None:
        raise ValueError("Cannot publish an index without existing build evidence")
    layout_document = source_layout(project)
    gradle_binding = None
    gradle_inputs = None
    if gradle_evidence is not None:
        from jjamtong.tools.build_inventory.gradle_source_evidence import verify_inputs
        if artifact_modules or classpath:
            raise ValueError("Gradle evidence currently supports source-only collection without an explicit classpath")
        evidence_root = Path(project["sourceRoot"])
        gradle_binding, checkout, gradle_snapshot = verify_inputs(
            gradle_evidence, evidence_root, project["tenant"], layout_document,
        )
        gradle_inputs = checkout, evidence_root, gradle_snapshot
    output = Path(output).absolute()
    if output.exists() or any(path.is_symlink() for path in (output, *output.parents)):
        raise ValueError("Analysis output must be a new directory without symlinks")
    output.mkdir(parents=True)
    source, layout = output / "source.json", output / "source-layout.json"
    workspace, receipt = output / "workspace.json", output / "receipt.json"
    gradle_snapshot_path = output / "gradle-build-snapshot.json"
    _write(layout, layout_document)
    try:
        staging = (TemporaryDirectory(dir=output, prefix=".gradle-source-")
                   if gradle_binding is not None else nullcontext())
        # Only our installed analyzer executes. The target's Gradle/Maven scripts do not.
        with staging as private_output:
            collected_source = Path(private_output) / source.name if private_output is not None else source
            command = [sys.executable, "-m", "jjamtong.tools.service_analysis.collect",
                       "--source", project["sourceRoot"], "--output", str(collected_source),
                       "--java-home", project["javaHome"], "--module-layout", str(layout),
                       "--label", project.get("label", Path(project["sourceRoot"]).name)]
            for jar, _size, _sha256 in classpath:
                command.extend(["--classpath-jar", str(jar)])
            if gradle_binding is not None:
                command.append("--include-all-selected-java")
            subprocess.run(command, check=True, timeout=180)
            if gradle_binding is not None:
                assert gradle_inputs is not None
                from jjamtong.tools.build_inventory.gradle_source_evidence import verify_collection
                from jjamtong.tools.build_inventory.inventory import save_snapshot
                checkout, evidence_root, gradle_snapshot = gradle_inputs
                verify_collection(_read_json(collected_source, MAX_SNAPSHOT_BYTES), gradle_binding, checkout,
                                  evidence_root, layout_document)
                save_snapshot(gradle_snapshot, gradle_snapshot_path)
                gradle_binding["snapshot"] = gradle_snapshot_path.name
                os.replace(collected_source, source)
        runtime = None
        index = None
        if selected:
            from jjamtong.tools.boot_evidence import publish
            from jjamtong.tools.service_analysis.runtime import SourceRuntimeWorkspace
            from jjamtong.tools.service_analysis.workspace import SourceWorkspace
            root = Path(project["sourceRoot"])
            build_record = _read_json(root / selected["buildManifest"], MAX_SNAPSHOT_BYTES)
            index_directory = output / "index"
            index = publish(root, selected["id"], build_record["build"], selected["includePackage"],
                            Path(project["javaHome"]), run_id, index_directory,
                            source_roots=selected["sourceRoots"], artifact_path=root / selected["artifact"],
                            build_manifest=root / selected["buildManifest"])
            binding = {"version": "current", "sourceRoot": str(root),
                       "repository": index["buildIdentity"]["repository"],
                       "revision": index["buildIdentity"]["revision"], "module": selected["id"],
                       "sourceRoots": selected["sourceRoots"],
                       "index": str(index_directory / (run_id + ".json")),
                       "manifest": str(index_directory / "build-manifest.json"),
                       "artifact": str(root / selected["artifact"]), "tenant": project["tenant"],
                       "sourceId": run_id, "ref": {"runId": run_id, "indexSha256": index["indexSha256"]}}
            runtime = output / "runtime.json"
            _write(runtime, {"schema": "jjamtong.service-runtime-binding.v1", "bindings": [binding]})
            verified = SourceRuntimeWorkspace(SourceWorkspace(source), runtime).runtime_context({})
            if verified["bindings"][0]["availability"] != "LINKED":
                raise ValueError("Collected source and existing build evidence do not match")
            if publish_index:
                from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
                store = PostgresEvidenceStore(os.environ["JJAMTONG_EVIDENCE_DSN"])
                store.initialize()
                store.publish(project["tenant"], index)
        baseline_output = None
        if baseline:
            _read_json(baseline, MAX_SNAPSHOT_BYTES)
            baseline_output = output / "baseline.json"
            shutil.copyfile(baseline, baseline_output)
        from jjamtong.tools.service_analysis.live import publish_workspace
        result = {"status": "PUBLISHED", "generation": run_id, "source": str(source),
                  "workspace": str(workspace), "layoutSha256": digest(layout_document),
                  "runtimeModule": selected["id"] if selected else None,
                  "indexStoreStatus": "PUBLISHED" if publish_index else "NOT_REQUESTED",
                  "moduleStatus": [{"module": item["id"], "runtime": "BUILD_LINKED" if item == selected else
                                    "NOT_SELECTED" if "artifact" in item else "NOT_CONFIGURED"}
                                   for item in project["modules"]],
                  "limitations": ["Build inputs are caller assertions, not remote build attestation.",
                                  "Target deployment, OTel instrumentation and export are configured independently."]}
        if index:
            result.update(buildIdentity=index["buildIdentity"],
                          ref={"runId": index["analysisRunId"], "indexSha256": index["indexSha256"]})
        if gradle_binding is not None:
            result["gradleSourceEvidence"] = gradle_binding
            if gradle_delivery is not None:
                result["gradleSourceDelivery"] = gradle_delivery
        _write(receipt, result)
        publish_workspace(workspace, generation=run_id, current=source, baseline=baseline_output, runtime=runtime)
        return result
    except BaseException as error:
        published = workspace.exists()
        if not published:
            receipt.unlink(missing_ok=True)
            if gradle_binding is not None:
                gradle_snapshot_path.unlink(missing_ok=True)
                source.unlink(missing_ok=True)
        _write(output / "failure.json", {"status": "FAILED", "errorType": type(error).__name__,
                                         "published": published})
        raise


class _CycleParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid analysis arguments. Use --help.\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # A leading option is invalid here. Its value may be sensitive, so
    # use the same redacted diagnostic as a misplaced call-cycles option.
    cycle_option = any(arg.partition("=")[0] in {"--index", "--approval", "--method"} for arg in argv)
    parser_type = _CycleParser if argv[:1] == ["call-cycles"] or cycle_option else argparse.ArgumentParser
    parser = parser_type(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    cycles = commands.add_parser("call-cycles", allow_abbrev=False, help="Find static cycles in one approved method index")
    cycles.add_argument("--index", action="append")
    cycles.add_argument("--approval", action="append")
    cycles.add_argument("--method", action="append", nargs=4, metavar=("MODULE", "CLASS", "NAME", "DESCRIPTOR"))
    inspect = commands.add_parser("inspect", help="Validate explicit project inputs without executing target code")
    inspect.add_argument("--project", required=True)
    record = commands.add_parser("record-build", help="Record caller-built artifact and source hashes; does not build")
    record.add_argument("--project", required=True)
    record.add_argument("--module", required=True)
    record.add_argument("--build-id", required=True)
    record.add_argument("--output")
    collect = commands.add_parser("collect", help="Collect mapped source and optional existing build evidence")
    collect.add_argument("--project", required=True)
    collect.add_argument("--output", required=True)
    collect.add_argument("--run-id", required=True)
    collect.add_argument("--runtime-module")
    collect.add_argument("--publish-index", action="store_true")
    collect.add_argument("--baseline")
    collect.add_argument("--gradle-evidence", help="Verify owner-exported Gradle evidence for this source-only run")
    gradle = commands.add_parser("collect-gradle", help="Use the selected layout from the owner's Gradle evidence")
    gradle.add_argument("--gradle-evidence", required=True)
    gradle.add_argument("--checkout", required=True)
    gradle.add_argument("--java-home", required=True)
    gradle.add_argument("--tenant", required=True)
    gradle.add_argument("--output", required=True)
    gradle.add_argument("--run-id", required=True)
    gradle.add_argument("--baseline")
    args = parser.parse_args(argv)
    if args.command == "call-cycles":
        from jjamtong.tools.method_evidence.call_cycles import run
        inputs = (args.index, args.approval, args.method)
        if any(values and len(values) > 1 for values in inputs):
            parser.error("duplicate selection")
        return run(*(values[0] if values else None for values in inputs))
    try:
        if args.command == "inspect":
            project = load_project(args.project)
            result = {"schema": SCHEMA, "status": "INPUTS_VALIDATED", "sourceLayout": source_layout(project),
                      "buildExecution": "NOT_PERFORMED"}
        elif args.command == "record-build":
            result = record_build(args.project, args.module, args.build_id, args.output)
        elif args.command == "collect-gradle":
            result = collect_gradle(args.gradle_evidence, args.checkout, args.java_home, args.tenant,
                                    args.output, args.run_id, args.baseline)
        else:
            result = collect_project(args.project, args.output, args.run_id, args.runtime_module,
                                     args.publish_index, args.baseline, gradle_evidence=args.gradle_evidence)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, type(error).__name__ + ": " + str(error) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
