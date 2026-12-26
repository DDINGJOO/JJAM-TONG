"""Validate an owner-exported Gradle model without running Gradle."""
from __future__ import annotations

from typing import Any

from .inventory import _exact, _file_set, _text, _timestamp, _validate_manifest, canonical_path
from .source_layout import SCHEMA as SOURCE_ROOTS_SCHEMA, _COMPLETE, _NON_SUCCESS, _module_id, _name

SCHEMA = "jjamtong.gradle-evaluated-model.v1"
SOURCE_EVIDENCE_SCHEMA = "jjamtong.gradle-source-evidence.v1"


def _files(value: Any, label: str) -> dict[str, Any]:
    item = _exact(value, {"state", "files"}, label)
    return {"state": item["state"], "files": _file_set(item, label)}


def _project_path(value: Any) -> str:
    """Validate Gradle's root or colon-separated project identity."""
    path = _text(value, "projectPath")
    if path == ":":
        return path
    segments = path.split(":")
    if (not path.startswith(":") or any(not segment or segment != segment.strip()
                                        or "/" in segment or "\\" in segment
                                        or "\x00" in segment for segment in segments[1:])):
        raise ValueError("invalid Gradle project path")
    return path


def _project_dir(value: Any) -> str:
    """Keep physical location independent of logical Gradle project identity."""
    if value == "":
        return value
    return canonical_path(value)


def to_build_manifest(document: Any) -> dict[str, Any]:
    """Convert a checked export to a v1 manifest, preserving non-success states."""
    root = _exact(document, {"schema", "repository", "revision", "build", "recordedAt", "producer", "gradleVersion", "wrapperVersion", "moduleCoverage", "modules"}, "Gradle model")
    if root["schema"] != SCHEMA:
        raise ValueError("unknown Gradle model schema")
    for name in ("repository", "revision", "build", "gradleVersion", "wrapperVersion"):
        _text(root[name], name)
    _timestamp(root["recordedAt"], "recordedAt")
    producer = _exact(root["producer"], {"name", "version"}, "producer")
    _text(producer["name"], "producer name"); _text(producer["version"], "producer version")
    if not isinstance(root["moduleCoverage"], str) or root["moduleCoverage"] not in {"complete", "partial"} or not isinstance(root["modules"], list) or not root["modules"]:
        raise ValueError("invalid module coverage")
    modules, ids, project_paths, provenance = [], set(), set(), []
    for raw in root["modules"]:
        module = _exact(raw, {"id", "projectPath", "projectDir", "buildFileName", "status", "sourceSets", "generatedSources", "artifacts", "classpath", "conditions", "dependencies"}, "Gradle module")
        identifier = _text(module["id"], "module id")
        if identifier in ids: raise ValueError("duplicate module id")
        ids.add(identifier)
        project_path = _project_path(module["projectPath"])
        if project_path in project_paths: raise ValueError("duplicate Gradle project path")
        project_paths.add(project_path)
        directory, filename = _project_dir(module["projectDir"]), canonical_path(module["buildFileName"])
        if "/" in filename: raise ValueError("buildFileName must not contain a directory")
        if not isinstance(module["status"], str) or module["status"] not in {"evaluated", "partial", "unresolved"}: raise ValueError("invalid Gradle module status")
        sets = module["sourceSets"]
        if not isinstance(sets, list) or not sets: raise ValueError("invalid source sets")
        source_files, source_states, source_sets, names = [], [], [], set()
        for source_set in sets:
            source_set = _exact(source_set, {"name", "sources"}, "source set")
            name = _text(source_set["name"], "source set name")
            if name in names: raise ValueError("duplicate source set")
            names.add(name)
            sources = _files(source_set["sources"], "source set sources")
            source_states.append(sources["state"])
            source_files.extend(sources["files"])
            source_sets.append({"name": name, "sources": sources})
        if len({item["path"] for item in source_files}) != len(source_files): raise ValueError("duplicate source path across source sets")
        if module["status"] == "evaluated" and any(state != "present" for state in source_states):
            raise ValueError("evaluated module has unavailable source set")
        dependencies = _exact(module["dependencies"], {"state", "modules"}, "dependencies")
        if not isinstance(dependencies["state"], str) or dependencies["state"] not in {"present", "unavailable"} or not isinstance(dependencies["modules"], list): raise ValueError("invalid dependencies")
        dependency_ids = [_text(item, "dependency module") for item in dependencies["modules"]]
        if len(set(dependency_ids)) != len(dependency_ids): raise ValueError("duplicate dependency module")
        if dependencies["state"] == "unavailable" and dependency_ids:
            raise ValueError("unavailable dependencies cannot list modules")
        modules.append({"id": identifier, "descriptor": filename if not directory else canonical_path(directory + "/" + filename), "dependencies": {"state": dependencies["state"], "modules": dependency_ids}, "artifacts": _files(module["artifacts"], "artifacts"), "inputs": {"sources": {"state": "present", "files": source_files} if module["status"] == "evaluated" else {"state": "unavailable", "files": []}, "generatedSources": _files(module["generatedSources"], "generated sources"), "classpath": _files(module["classpath"], "classpath"), "toolchain": {"state": "unavailable", "files": []}, "conditions": _files(module["conditions"], "conditions")}})
        provenance.append({"id": identifier, "projectPath": project_path, "projectDir": directory, "buildFileName": filename, "status": module["status"], "sourceSetNames": sorted(names), "sourceSets": source_sets})
    if root["moduleCoverage"] == "complete" and (any(item["status"] != "evaluated" for item in provenance) or any(dep not in ids for module in modules for dep in module["dependencies"]["modules"])):
        raise ValueError("complete Gradle model has unresolved modules")
    manifest = _validate_manifest({"schema": "jjamtong.build-manifest.v1", "repository": root["repository"], "revision": root["revision"], "build": root["build"], "recordedAt": root["recordedAt"], "producer": producer, "moduleCoverage": root["moduleCoverage"], "modules": modules})
    return {"manifest": manifest, "provenance": {"gradleVersion": root["gradleVersion"], "wrapperVersion": root["wrapperVersion"], "modules": provenance}}


def selection_by_module(selection: Any) -> dict[str, list[str]]:
    """Read explicit #208 selections without resolving repository paths."""
    requested = _exact(selection, {"modules"}, "source-root selection")["modules"]
    if not isinstance(requested, list) or not requested:
        raise ValueError("missing selected modules")
    selected = {}
    for raw in requested:
        item = _exact(raw, {"id", "sourceSets"}, "selected module")
        identifier = _module_id(item["id"], "selected module id")
        names = item["sourceSets"]
        if identifier in selected or not isinstance(names, list) or not names:
            raise ValueError("ambiguous or empty selected module")
        checked = [_name(name, "selected source set name") for name in names]
        if len(set(checked)) != len(checked):
            raise ValueError("duplicate selected source set")
        selected[identifier] = checked
    return selected


def selected_source_sets(
    converted_module: dict[str, Any], declaration: Any, names: list[str],
) -> list[dict[str, Any]]:
    """Join declared roots to the model's file evidence for exactly the selected sets.

    Non-complete directory declarations retain their status and empty path list.
    The caller decides whether the evidence is sufficient for its use.
    """
    identifier = converted_module["id"]
    declared_modules = _exact(declaration, {"schema", "modules"}, "source-root declaration")
    if declared_modules["schema"] != SOURCE_ROOTS_SCHEMA or not isinstance(declared_modules["modules"], list):
        raise ValueError("invalid source-root declaration")
    modules = {}
    for raw in declared_modules["modules"]:
        module = _exact(raw, {"id", "sourceSets"}, "declared module")
        module_id = _module_id(module["id"], "declared module id")
        if module_id in modules or not isinstance(module["sourceSets"], list):
            raise ValueError("duplicate or invalid root declaration")
        modules[module_id] = module["sourceSets"]

    declarations = {}
    for raw in modules.get(identifier, ()):
        source_set = _exact(raw, {"name", "status", "directories"}, "declared source set")
        name = _name(source_set["name"], "declared source set name")
        if name in declarations:
            raise ValueError("duplicate source set declaration")
        declarations[name] = source_set

    evaluated = {item["name"]: item["sources"] for item in converted_module["sourceSets"]}
    result = []
    for name in sorted(names):
        if name not in declarations or name not in evaluated:
            raise ValueError("missing selected source set evidence")
        item = declarations[name]
        status, directories = item["status"], item["directories"]
        if (not isinstance(status, str) or status not in {_COMPLETE, *_NON_SUCCESS}
                or not isinstance(directories, list)
                or (status != _COMPLETE and directories)):
            raise ValueError("invalid selected source directory declaration")
        paths = []
        for raw in directories:
            directory = _exact(raw, {"path", "origin"}, "source directory")
            if directory["origin"] != "gradle-source-set-java":
                raise ValueError("unsupported source directory origin")
            paths.append(canonical_path(directory["path"]))
        result.append({"name": name, "status": status, "directories": sorted(paths),
                       "sources": evaluated[name]})
    return result
