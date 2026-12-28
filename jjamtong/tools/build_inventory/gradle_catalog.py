"""Publish one declared Gradle service from a digest-pinned local approval."""
from __future__ import annotations

from hashlib import sha256
import logging
import os
from pathlib import Path, PurePosixPath
import re
import tempfile

from jjamtong.tools.service_analysis.catalog import (
    CatalogSnapshot, _SCHEMA as CATALOG_SCHEMA, _identifier, _path,
)

from .discovery import (
    MAX_DESCRIPTOR_BYTES, MODE, _INCLUDE_GROOVY, _INCLUDE_PARENS, _LITERAL, _REMAP,
    _literals, _project_id, _relative_path, _top_level_statements, discover_gradle,
)
from .inventory import (
    MANIFEST_SCHEMA, SNAPSHOT_SCHEMA, ReadLimitExceeded, SafeReader,
    _exact, _json_no_duplicates, canonical_json, canonical_path,
)

APPROVAL_SCHEMA = "jjamtong.local-gradle-catalog-approval.v1"
_MAX_APPROVAL_BYTES = 128 * 1024
_MAX_FILES = 128
_MAX_TOTAL_BYTES = 8 * MAX_DESCRIPTOR_BYTES
_SETTINGS = ("settings.gradle", "settings.gradle.kts")
_BUILDS = ("build.gradle", "build.gradle.kts")
_HEX_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_MODULE = re.compile(r"(?::[A-Za-z0-9_-][A-Za-z0-9_.-]*)+")
_LAYOUT_TOKENS = re.compile(
    r"//[^\n]*"
    r"|/\*.*?\*/"
    r"|'[^'\\]*(?:\\.[^'\\]*)*'"
    r'|"[^"\\]*(?:\\.[^"\\]*)*"'
    r"|(?P<unsupported_whitespace>[^\S \t\r\n])",
    re.DOTALL,
)
_DISCOVERY_LIMITATIONS = {
    "declared settings literals only; Gradle settings are not executed",
    "dependencies, artifacts, classpath, toolchain, conditions, and runtime are unresolved",
}
_INCIDENTAL_GAPS = {"root build file missing", "declared module build file missing"}


class _Rejected(Exception):
    def __init__(self, state, reason):
        self.status = {"state": state, "reasons": [reason]}


def _restricted():
    return _Rejected("AUTHORIZATION_RESTRICTED", "CATALOG_SCOPE_RESTRICTED")


def _layout_unsupported():
    return _Rejected("UNSUPPORTED", "GRADLE_LAYOUT_UNSUPPORTED")


def _literal_path(value):
    value = canonical_path(_path(value))
    if "*" in value or ".git" in value.lower().split("/"):
        raise ValueError("not a literal project path")
    return value


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _valid_module(value):
    return (isinstance(value, str) and len(value) <= 512
            and (value == ":" or (_MODULE.fullmatch(value)
                                  and not any(part.endswith(".") for part in value.split(":")))))


def _approval(raw):
    doc = _json_no_duplicates(raw)
    schema = doc.get("schema") if isinstance(doc, dict) else None
    if isinstance(schema, str) and schema not in (APPROVAL_SCHEMA, MANIFEST_SCHEMA, SNAPSHOT_SCHEMA):
        raise _Rejected("UNSUPPORTED", "APPROVAL_SCHEMA_UNSUPPORTED")
    _exact(doc, {"schema", "tenantId", "repositoryRef", "directory", "revision",
                 "serviceId", "module", "settingsPath", "files"}, "approval")
    if schema != APPROVAL_SCHEMA:
        raise ValueError("missing approval schema")
    for key in ("tenantId", "repositoryRef", "serviceId"):
        _identifier(doc[key])
    directory = _exact(doc["directory"], {"device", "inode"}, "directory identity")
    if any(type(directory[key]) is not int or directory[key] < 0 for key in directory):
        raise ValueError("invalid directory identity")
    module = _exact(doc["module"], {"id", "path", "descriptor"}, "module")
    if not _matches(_COMMIT, doc["revision"]):
        raise ValueError("invalid revision")
    if not _valid_module(module["id"]):
        raise _layout_unsupported()
    module_path = module["path"] if module["path"] == "." else _literal_path(module["path"])
    descriptor = PurePosixPath(_literal_path(module["descriptor"]))
    if doc["settingsPath"] not in _SETTINGS or descriptor.name not in _BUILDS:
        raise _layout_unsupported()
    if str(descriptor.parent) != module_path or (module["id"] == ":") != (module_path == "."):
        raise _restricted()

    files = doc["files"]
    if not isinstance(files, list):
        raise ValueError("invalid approved file list")
    if len(files) > _MAX_FILES:
        raise _Rejected("PARTIAL", "APPROVED_FILE_LIMIT")
    pins, build_dirs = {}, set()
    for entry in files:
        _exact(entry, {"path", "sha256"}, "approved file")
        path = _literal_path(entry["path"])
        if path in pins or not _matches(_HEX_SHA256, entry["sha256"]):
            raise ValueError("invalid approved file pin")
        if path != doc["settingsPath"]:
            build = PurePosixPath(path)
            if build.name not in _BUILDS or build.parent in build_dirs:
                raise _layout_unsupported()
            build_dirs.add(build.parent)
        pins[path] = entry["sha256"]
    if doc["settingsPath"] not in pins or module["descriptor"] not in pins:
        raise ValueError("missing settings or selected descriptor approval")
    return doc, pins


def _load_approval(path, digest, excluded_directory):
    if not _matches(_HEX_SHA256, digest):
        raise _Rejected("UNKNOWN", "APPROVAL_UNCONFIRMED")
    path = Path(path).absolute()
    try:
        with SafeReader(path.parent, file_limit=_MAX_APPROVAL_BYTES,
                        excluded_directory=excluded_directory, reject_parent_components=True) as reader:
            raw = reader.read_bytes(path.name, max_bytes=_MAX_APPROVAL_BYTES)
        if sha256(raw).hexdigest() != digest:
            raise _restricted()
        return _approval(raw)
    except ReadLimitExceeded:
        raise _Rejected("PARTIAL", "APPROVAL_BYTE_LIMIT") from None
    except (OSError, ValueError, RecursionError):
        raise _Rejected("UNKNOWN", "APPROVAL_UNCONFIRMED") from None


def _pinned_bytes(reader, path, digest):
    try:
        data = reader.read_bytes(path, max_bytes=MAX_DESCRIPTOR_BYTES)
    except ReadLimitExceeded:
        raise _Rejected("PARTIAL", "DESCRIPTOR_BYTE_LIMIT") from None
    except ValueError as error:
        if isinstance(error.__cause__, FileNotFoundError):
            return None
        raise _restricted() from None
    if sha256(data).hexdigest() != digest:
        raise _restricted()
    return data


def _check_literal_layout(data, settings_path):
    """Reject layout ambiguity that the discovery parser does not model."""
    text = data.decode("utf-8")
    if "\x00" in text or "\r" in text.replace("\r\n", "\n"):
        raise _layout_unsupported()
    statements, unresolved = _top_level_statements(text)
    if unresolved:
        raise _layout_unsupported()

    kotlin = settings_path.endswith(".kts")
    # Discovery accepts broader whitespace and ends block comments at the first closing delimiter.
    for match in _LAYOUT_TOKENS.finditer(text):
        token = match.group()
        if match.group("unsupported_whitespace") or (
            kotlin and token.startswith("/*") and token.find("/*", 2) != -1
        ):
            raise _layout_unsupported()

    projects, remaps = set(), set()
    for statement in statements:
        if kotlin and any(token.startswith("'") for token in re.findall(_LITERAL, statement)):
            raise _layout_unsupported()
        include = _INCLUDE_PARENS.fullmatch(statement) or _INCLUDE_GROOVY.fullmatch(statement)
        if include:
            if kotlin and include.re is _INCLUDE_GROOVY:
                raise _layout_unsupported()
            for literal in _literals(include.group(1)):
                project = _project_id(literal)
                if project == ":" or not _valid_module(project) or project in projects:
                    raise _layout_unsupported()
                projects.add(project)
        remap = _REMAP.fullmatch(statement)
        if remap:
            project, path = _literals(statement)
            project = _project_id(project)
            if project not in projects or project in remaps:
                raise _layout_unsupported()
            _literal_path(_relative_path(path))
            remaps.add(project)

    # Discovery does not model a parent's directory override for an included child.
    for child in projects:
        parent = child.rpartition(":")[0]
        while parent:
            if parent in remaps:
                raise _layout_unsupported()
            parent = parent.rpartition(":")[0]


def _write_stage(root, path, data):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        stream.write(data)


def _discover_approved(reader, approval, pins):
    settings = approval["settingsPath"]
    data = _pinned_bytes(reader, settings, pins[settings])
    if data is None:
        raise _Rejected("PARTIAL", "APPROVED_FILE_MISSING")
    try:
        _check_literal_layout(data, settings)
    except ValueError:
        raise _layout_unsupported() from None

    missing = False
    with tempfile.TemporaryDirectory(prefix="jjamtong-gradle-") as directory:
        isolated = Path(directory).resolve()
        _write_stage(isolated, settings, data)
        for path, digest in pins.items():
            if path == settings:
                continue
            data = _pinned_bytes(reader, path, digest)
            if data is None:
                missing = True
            else:
                _write_stage(isolated, path, data)
        discovered = discover_gradle(str(isolated), entry=settings)

    limits = set(discovered["limitations"]) - _DISCOVERY_LIMITATIONS
    if (discovered["status"] not in ("OK", "PARTIAL")
            or discovered.get("settingsPath") != settings
            or discovered.get("settingsSha256") != pins[settings]
            or limits - {"module limit reached"}
            or any(gap["reason"] not in _INCIDENTAL_GAPS for gap in discovered["gaps"])):
        raise _layout_unsupported()
    if "module limit reached" in limits:
        raise _Rejected("PARTIAL", "GRADLE_MODULE_LIMIT")
    declared = approval["module"]
    selected = next((item for item in discovered["candidates"] if item["id"] == declared["id"]), None)
    if selected is None or (selected["projectDir"] or ".") != declared["path"]:
        raise _restricted()
    if missing:
        raise _Rejected("PARTIAL", "APPROVED_FILE_MISSING")
    if (selected["buildFilePath"], selected["buildFileSha256"]) != (
            declared["descriptor"], pins[declared["descriptor"]]):
        raise _restricted()
    return selected


def _catalog(approval, approval_sha256, selected, settings_sha256):
    tenant, service, repo = (approval[key] for key in ("tenantId", "serviceId", "repositoryRef"))
    snapshot_id = "gradle-" + approval_sha256
    status = {"state": "AVAILABLE", "reasons": []}
    provenance = {
        "origin": "owner-approved-local-declaration",
        "observedAt": None, "recordedAt": None, "knownAt": None,
        "effectiveFrom": None, "effectiveTo": None,
        "version": {
            "approvalSchema": APPROVAL_SCHEMA, "approvalSha256": approval_sha256,
            "revision": approval["revision"],
        },
        "reasons": ["OBSERVED_AT_UNKNOWN", "RECORDED_AT_UNKNOWN",
                    "EFFECTIVE_INTERVAL_UNKNOWN", "KNOWN_AT_UNKNOWN"],
    }
    link_origin = {
        **provenance,
        "version": {
            **provenance["version"],
            "discoveryMode": MODE,
            "settingsPath": approval["settingsPath"], "settingsSha256": settings_sha256,
            "moduleId": selected["id"], "modulePath": selected["projectDir"] or ".",
            "descriptor": selected["buildFilePath"], "descriptorSha256": selected["buildFileSha256"],
        },
    }
    return {
        "schema": CATALOG_SCHEMA, "snapshotId": snapshot_id, "tenantId": tenant,
        "status": status, "provenance": provenance,
        "services": [{"serviceId": service, "displayName": service, "status": status,
                      "provenance": provenance}],
        "repositories": [{"repositoryId": repo, "displayName": repo, "sourceRef": repo,
                          "sourceKind": "git", "sourceScope": tenant, "status": status,
                          "provenance": provenance}],
        "links": [{"serviceRepositoryLinkId": snapshot_id, "serviceId": service, "repositoryId": repo,
                   "displayName": service, "role": "source", "pathScope": link_origin["version"]["modulePath"],
                   "trust": "DECLARED", "status": status, "provenance": link_origin}],
    }


def _publish(output, payload):
    destination = Path(output)
    # Link complete bytes to a fresh name so concurrent attempts cannot overwrite it.
    staging = tempfile.NamedTemporaryFile(dir=destination.parent, delete=False)
    try:
        with staging:
            staging.write(payload)
            staging.flush()
            os.fsync(staging.fileno())
        os.link(staging.name, destination)
    finally:
        try:
            os.unlink(staging.name)
        except OSError:
            logging.getLogger(__name__).warning("CATALOG_STAGING_CLEANUP_FAILED")


def publish_gradle_service(root, approval_path, approval_sha256, output):
    if os.name != "posix" or not all(hasattr(os, name) for name in (
            "O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")):
        return {"status": {"state": "UNSUPPORTED", "reasons": ["LOCAL_FILE_READ_UNSUPPORTED"]}}
    try:
        try:
            with SafeReader(root, total_limit=_MAX_TOTAL_BYTES, file_limit=MAX_DESCRIPTOR_BYTES,
                            reject_parent_components=True) as reader:
                identity = reader.directory_identity
                approval, pins = _load_approval(approval_path, approval_sha256, identity)
                directory = approval["directory"]
                if identity != (directory["device"], directory["inode"]):
                    raise _restricted()
                selected = _discover_approved(reader, approval, pins)
        except ValueError:
            raise _restricted() from None
        except OSError:
            raise _Rejected("UNKNOWN", "EVIDENCE_IO_FAILED") from None

        document = _catalog(approval, approval_sha256, selected, pins[approval["settingsPath"]])
        payload = canonical_json(document)
        digest = sha256(payload).hexdigest()
        CatalogSnapshot(payload, document["snapshotId"], digest, document["tenantId"])
        _publish(output, payload)
    except _Rejected as error:
        return {"status": error.status}
    except FileExistsError:
        return {"status": {"state": "UNKNOWN", "reasons": ["OUTPUT_ALREADY_EXISTS"]}}
    except (ValueError, OSError):
        return {"status": {"state": "UNKNOWN", "reasons": ["CATALOG_PUBLICATION_FAILED"]}}
    return {"status": document["status"], "snapshotId": document["snapshotId"],
            "tenantId": document["tenantId"], "sha256": digest}
