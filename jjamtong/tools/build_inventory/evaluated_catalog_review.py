"""Prepare a local catalog review from a pinned Gradle export and owner approval."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import PurePosixPath, PureWindowsPath
import re
import sys

from jjamtong.tools.service_analysis.catalog import (
    CatalogSnapshot, _SCHEMA as CATALOG_SCHEMA, _identifier, _path, _text,
)

from .evaluated_gradle import (
    SCHEMA as MODEL_SCHEMA, SOURCE_EVIDENCE_SCHEMA, SOURCE_ROOTS_SCHEMA,
    selected_source_sets, selection_by_module, to_build_manifest,
)
from .inventory import _MANIFEST_LIMIT, _exact, _json_no_duplicates, canonical_json
from .source_layout import _module_id

APPROVAL_SCHEMA = "jjamtong.evaluated-catalog-approval.v1"
_MAX_APPROVAL_BYTES = 16 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}")
_APPROVAL_FIELDS = {
    "schema", "exportSha256", "tenantId", "serviceId", "repositoryRef",
    "repository", "revision", "moduleId", "allowedPath", "gradleBuildRoot",
}


def _outcome(state, reason):
    return {"status": {"state": state, "reasons": [reason]}}


def _validate_approval(document):
    _exact(document, _APPROVAL_FIELDS, "owner approval")
    if document["schema"] != APPROVAL_SCHEMA:
        raise ValueError("invalid approval schema")
    digest = document["exportSha256"]
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ValueError("invalid approved digest")
    for key in ("tenantId", "serviceId", "repositoryRef"):
        _identifier(document[key])
    for key in ("repository", "revision"):
        _text(document[key], "INVALID_APPROVAL_IDENTITY")
        if document[key] != document[key].strip():
            raise ValueError("invalid approved identity")
    _module_id(document["moduleId"], "approved module id")
    for key in ("allowedPath", "gradleBuildRoot"):
        path = _path(document[key])
        if "*" in path or not _is_portable_path(path):
            raise ValueError("approval requires literal repository paths")
    return document


def _unsupported_schema(document, supported):
    declared = document.get("schema") if isinstance(document, dict) else None
    return isinstance(declared, str) and bool(declared.strip()) and declared != supported


def _within(path, scope):
    return scope == "." or path == scope or path.startswith(scope + "/")


def _is_portable_path(path):
    """Apply the review boundary to an already canonical relative path."""
    return not PureWindowsPath(path).drive and path.isprintable() and ".git" not in path.lower().split("/")


def _repository_path(build_root: str, build_path: str) -> str:
    """Compose validated POSIX paths using the owner-declared build root."""
    if build_root == ".":
        return build_path
    if build_path == ".":
        return build_root
    return f"{build_root}/{build_path}"


def _check_selection(sets, scope, build_root, module_path, descriptor):
    paths = [module_path, descriptor]
    for item in sets:
        paths.extend(item["directories"])
        paths.extend(file["path"] for file in item["sources"]["files"])
    # A repository prefix could hide a drive prefix in a build-relative path.
    if any(not _is_portable_path(path) for path in paths):
        return _outcome("UNKNOWN", "SELECTED_PATH_EVIDENCE_INVALID")
    if any(not _within(_repository_path(build_root, path), scope) for path in paths):
        return _outcome("AUTHORIZATION_RESTRICTED", "CATALOG_SCOPE_RESTRICTED")

    selected_roots = [[PurePosixPath(path) for path in item["directories"]] for item in sets]
    roots = [root for directories in selected_roots for root in directories]
    root_paths = set(roots)
    if len(roots) != len(root_paths) or any(root_paths.intersection(root.parents) for root in root_paths):
        return _outcome("UNKNOWN", "SELECTED_PATH_EVIDENCE_AMBIGUOUS")
    file_paths = {PurePosixPath(descriptor)}
    for item, directories in zip(sets, selected_roots):
        files = item["sources"]["files"]
        if (item["status"] != "complete" or not directories
                or item["sources"]["state"] != "present"
                or not any(file["path"].endswith(".java") for file in files)):
            return _outcome("UNKNOWN", "SELECTED_PATH_EVIDENCE_INCOMPLETE")
        if any(not _SHA256.fullmatch(file["sha256"]) for file in files):
            return _outcome("UNKNOWN", "SELECTED_FILE_DIGEST_INVALID")
        directory_paths = set(directories)
        sources = {PurePosixPath(file["path"]) for file in files}
        if any(directory_paths.isdisjoint(file.parents) for file in sources):
            return _outcome("UNKNOWN", "SELECTED_FILE_ROOT_MISMATCH")
        file_paths.update(sources)

    # The evaluated directories and files must form a single tree within the build.
    directory_paths = root_paths | {PurePosixPath(module_path)}
    if (not file_paths.isdisjoint(directory_paths)
            or any(not file_paths.isdisjoint(path.parents) for path in directory_paths | file_paths)):
        return _outcome("UNKNOWN", "SELECTED_PATH_EVIDENCE_AMBIGUOUS")
    return None


def _coverage_reasons(manifest, manifest_module, model_module):
    reasons = ["REGISTRATION_PENDING"]
    if manifest["moduleCoverage"] == "partial":
        reasons.append("MODULE_COVERAGE_PARTIAL")
    if model_module["status"] != "evaluated":
        reasons.append("MODULE_EVALUATION_" + model_module["status"].upper())
    evidence = {
        "ARTIFACTS": manifest_module["artifacts"],
        "DEPENDENCIES": manifest_module["dependencies"],
        "GENERATED_SOURCES": manifest_module["inputs"]["generatedSources"],
        "CLASSPATH": manifest_module["inputs"]["classpath"],
        "TOOLCHAIN": manifest_module["inputs"]["toolchain"],
        "CONDITIONS": manifest_module["inputs"]["conditions"],
    }
    reasons.extend(name + "_UNAVAILABLE" for name, value in evidence.items()
                   if value["state"] == "unavailable")
    return reasons


def _review_snapshot(approval, converted, model_module, manifest_module, module_path, descriptor):
    manifest, evaluation = converted["manifest"], converted["provenance"]
    tenant, service, repo_ref = (approval[key] for key in ("tenantId", "serviceId", "repositoryRef"))
    snapshot_id = "review-" + sha256(canonical_json(approval)).hexdigest()
    status = {"state": "PARTIAL", "reasons": _coverage_reasons(manifest, manifest_module, model_module)}
    version = {"revision": approval["revision"], "exportSha256": approval["exportSha256"]}
    approval_origin = {
        "origin": "owner-approved-local-declaration",
        "observedAt": None, "recordedAt": None, "effectiveFrom": None, "effectiveTo": None,
        "knownAt": None, "version": {**version, "gradleBuildRoot": approval["gradleBuildRoot"]},
        "reasons": ["OBSERVED_AT_UNKNOWN", "RECORDED_AT_UNKNOWN",
                    "EFFECTIVE_INTERVAL_UNKNOWN", "KNOWN_AT_UNKNOWN"],
    }
    gradle_origin = {
        **approval_origin, "origin": "gradle-evaluated-source", "recordedAt": manifest["recordedAt"],
        "version": {
            **version, "moduleId": model_module["id"], "modulePath": module_path,
            "projectPath": model_module["projectPath"], "descriptor": descriptor,
            "build": manifest["build"], "gradleVersion": evaluation["gradleVersion"],
            "wrapperVersion": evaluation["wrapperVersion"], "exportSchema": SOURCE_EVIDENCE_SCHEMA,
            "producer": manifest["producer"]["name"], "producerVersion": manifest["producer"]["version"],
        },
        "reasons": ["OBSERVED_AT_UNKNOWN", "EFFECTIVE_INTERVAL_UNKNOWN", "KNOWN_AT_UNKNOWN"],
    }
    return {
        "schema": CATALOG_SCHEMA, "snapshotId": snapshot_id, "tenantId": tenant,
        "status": status, "provenance": gradle_origin,
        "services": [{"serviceId": service, "displayName": service, "status": status,
                      "provenance": approval_origin}],
        "repositories": [{"repositoryId": repo_ref, "displayName": repo_ref,
                          "sourceRef": repo_ref, "sourceKind": "repository", "sourceScope": tenant,
                          "status": status, "provenance": approval_origin}],
        "links": [{"serviceRepositoryLinkId": snapshot_id, "serviceId": service,
                   "repositoryId": repo_ref, "displayName": service, "role": "source",
                   "pathScope": approval["allowedPath"], "trust": "DECLARED", "status": status,
                   "provenance": gradle_origin}],
    }


def _parse_approval(approval_bytes):
    if type(approval_bytes) is not bytes or not 0 < len(approval_bytes) <= _MAX_APPROVAL_BYTES:
        return None, _outcome("UNKNOWN", "APPROVAL_NOT_AVAILABLE")
    try:
        approval = _json_no_duplicates(approval_bytes)
        if _unsupported_schema(approval, APPROVAL_SCHEMA):
            return None, _outcome("UNSUPPORTED", "APPROVAL_SCHEMA_UNSUPPORTED")
        return _validate_approval(approval), None
    except (ValueError, RecursionError):
        return None, _outcome("UNKNOWN", "APPROVAL_INCOMPLETE_OR_INVALID")


def _review_approved(export_bytes, approval):
    if export_bytes is None or export_bytes == b"":
        return _outcome("MISSING", "GRADLE_EXPORT_NOT_AVAILABLE")
    if type(export_bytes) is not bytes or len(export_bytes) > _MANIFEST_LIMIT:
        return _outcome("UNKNOWN", "GRADLE_EXPORT_INVALID")
    if sha256(export_bytes).hexdigest() != approval["exportSha256"]:
        return _outcome("AUTHORIZATION_RESTRICTED", "CATALOG_SCOPE_RESTRICTED")

    try:
        evidence = _json_no_duplicates(export_bytes)
    except (ValueError, RecursionError):
        return _outcome("UNKNOWN", "GRADLE_EXPORT_INVALID")
    if _unsupported_schema(evidence, SOURCE_EVIDENCE_SCHEMA):
        return _outcome("UNSUPPORTED", "GRADLE_EXPORT_SCHEMA_UNSUPPORTED")

    try:
        _exact(evidence, {"schema", "model", "sourceRoots", "selection"}, "Gradle source evidence")
        if evidence["schema"] != SOURCE_EVIDENCE_SCHEMA:
            raise ValueError("invalid Gradle export schema")
        schemas = {"model": MODEL_SCHEMA, "sourceRoots": SOURCE_ROOTS_SCHEMA}
        if any(_unsupported_schema(evidence[key], schema) for key, schema in schemas.items()):
            return _outcome("UNSUPPORTED", "GRADLE_EXPORT_SCHEMA_UNSUPPORTED")
        converted = to_build_manifest(evidence["model"])
        manifest = converted["manifest"]
        if any(manifest[key] != approval[key] for key in ("repository", "revision")):
            return _outcome("AUTHORIZATION_RESTRICTED", "CATALOG_SCOPE_RESTRICTED")
        selection = selection_by_module(evidence["selection"])
        identifier = approval["moduleId"]
        if set(selection) != {identifier}:
            return _outcome("AUTHORIZATION_RESTRICTED", "CATALOG_SCOPE_RESTRICTED")
        model_module = next(item for item in converted["provenance"]["modules"] if item["id"] == identifier)
        manifest_module = next(item for item in manifest["modules"] if item["id"] == identifier)
        sets = selected_source_sets(model_module, evidence["sourceRoots"], selection[identifier])
        module_path = model_module["projectDir"] or "."
        descriptor = manifest_module["descriptor"]
        build_root = approval["gradleBuildRoot"]
        issue = _check_selection(sets, approval["allowedPath"], build_root, module_path, descriptor)
        if issue is not None:
            return issue
        snapshot = _review_snapshot(
            approval, converted, model_module, manifest_module,
            _repository_path(build_root, module_path), _repository_path(build_root, descriptor),
        )
        payload = canonical_json(snapshot)
        digest = sha256(payload).hexdigest()
        CatalogSnapshot(payload, snapshot["snapshotId"], digest, approval["tenantId"])
    except (ValueError, RecursionError, StopIteration):
        return _outcome("UNKNOWN", "GRADLE_REVIEW_EVIDENCE_INCOMPLETE_OR_INVALID")
    return {
        "status": snapshot["status"], "review": snapshot, "reviewSha256": digest,
        "sourceSelection": [
            {"name": item["name"],
             "directories": [_repository_path(build_root, path) for path in item["directories"]]}
            for item in sets
        ],
    }


def review_export(export_bytes: bytes | None, approval_bytes: bytes | None) -> dict:
    """Review two byte streams using an owner declaration authenticated by the caller.

    The export digest binds the declaration to the evidence. The declaration
    supplies the build root's position in the repository.
    """
    approval, failure = _parse_approval(approval_bytes)
    return failure if failure is not None else _review_approved(export_bytes, approval)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "catalog review input rejected\n")


def _read(path, limit):
    if path is None:
        return None
    try:
        with open(path, "rb") as stream:
            return stream.read(limit + 1)
    except FileNotFoundError:
        return None


def _review_files(export_path, approval_path):
    try:
        approval_bytes = _read(approval_path, _MAX_APPROVAL_BYTES)
    except (OSError, ValueError):
        return _outcome("UNKNOWN", "APPROVAL_READ_FAILED")
    approval, failure = _parse_approval(approval_bytes)
    if failure is not None:
        return failure
    try:
        export_bytes = _read(export_path, _MANIFEST_LIMIT)
    except (OSError, ValueError):
        return _outcome("UNKNOWN", "GRADLE_EXPORT_READ_FAILED")
    return _review_approved(export_bytes, approval)


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--export", help="owner's Gradle source evidence JSON file")
    parser.add_argument("--approval", help="separately approved local declaration JSON file")
    args = parser.parse_args(argv)
    outcome = _review_files(args.export, args.approval)
    sys.stdout.write(json.dumps(outcome, ensure_ascii=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
