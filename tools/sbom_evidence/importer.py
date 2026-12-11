"""Normalize a deliberately narrow, evidence-preserving SBOM subset.

This module reads CycloneDX JSON 1.6 and SPDX JSON 2.3 JSON documents.  It is
not a schema validator, generator, vulnerability scanner, or package-truth
oracle.  In particular, package hashes and licenses remain producer claims.
"""
from __future__ import annotations

import copy
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any


SCHEMA = "jjamtong.sbom-evidence.v1"
IMPORTER = "sbom-evidence-v1"
MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_ARTIFACT_BYTES = 2 * 1024**3
MAX_RECORDS = 50_000
_SPDX_ID = re.compile(r"^SPDXRef-[A-Za-z0-9.-]+$")


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _parse_json(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))


def _load(raw: bytes) -> dict[str, Any]:
    if not isinstance(raw, bytes) or len(raw) > MAX_INPUT_BYTES:
        raise ValueError("input exceeds 10 MiB limit")
    try:
        value = _parse_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("invalid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("SBOM root must be an object")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid {label}")
    return value


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"invalid {label}")
    if len(value) > MAX_RECORDS:
        raise ValueError(f"{label} exceeds record limit")
    return value


def _clone(value: Any) -> Any:
    return copy.deepcopy(value)


def _licenses(value: Any) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("invalid licenses")
    return _clone(value)


def _references(value: Any, label: str) -> list[str]:
    values = _list(value, label)
    return [_text(item, label + " reference") for item in values]


def _duplicates(ids: list[str]) -> set[str]:
    return {identifier for identifier, count in Counter(ids).items() if count > 1}


def _unknown_claim(field: str, value: Any, reason: str) -> dict[str, Any]:
    return {"field": field, "status": "PARTIAL", "provenance": "source document", "reason": reason, "value": _clone(value)}


def _declared_or_unknown(value: Any, field: str, reason: str) -> tuple[dict[str, Any], list[str]]:
    if value is None:
        return ({"status": "UNKNOWN", "provenance": field, "reason": reason}, [reason])
    if isinstance(value, str) and not value.strip():
        raise ValueError(f"invalid {field}")
    return ({"status": "DECLARED", "provenance": field, "value": _clone(value), "reason": "producer claim; not trusted provenance"}, [])


def _status(components: list[dict[str, Any]], relationships: list[dict[str, Any]], limitations: list[str]) -> str:
    if limitations or any(item["identityState"] != "resolved" for item in components):
        return "PARTIAL"
    if any(item["state"] != "resolved" for item in relationships):
        return "PARTIAL"
    return "ACCEPTED"


def _edge(source: str, target: str, relation: str, known: set[str], ambiguous: set[str], seen: set[tuple[str, str, str]]) -> dict[str, Any]:
    if not isinstance(source, str) or not source.strip() or not isinstance(target, str) or not target.strip():
        raise ValueError("invalid relationship reference")
    if not isinstance(relation, str) or not relation.strip():
        raise ValueError("invalid relationship type")
    state = "resolved"
    if source in ambiguous or target in ambiguous:
        state = "ambiguous-reference"
    elif source not in known or target not in known:
        state = "dangling-reference"
    key = (source, target, relation)
    if key in seen and state == "resolved":
        state = "duplicate-claim"
    seen.add(key)
    return {"from": source, "to": target, "relationship": relation, "state": state}


def _cyclonedx_definition_refs(entries: Any, child_field: str | None = None) -> list[str]:
    pending = list(entries) if isinstance(entries, list) else []
    refs: list[str] = []
    while pending:
        entry = pending.pop()
        if not isinstance(entry, dict):
            continue
        ref = entry.get("bom-ref")
        if isinstance(ref, str) and ref.strip():
            refs.append(ref)
        children = entry.get(child_field) if child_field else None
        if isinstance(children, list):
            pending.extend(children)
    return refs


def _cyclonedx(document: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    if document.get("bomFormat") != "CycloneDX":
        raise ValueError("invalid CycloneDX bomFormat")
    version = document.get("specVersion")
    if version != "1.6":
        raise NotImplementedError("unsupported CycloneDX specVersion")
    revision = document.get("version", 1)
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("invalid CycloneDX document version")
    revision_provenance = "CycloneDX source.version" if "version" in document else "CycloneDX schema default"
    metadata = document.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError("invalid CycloneDX metadata")
    metadata = metadata or {}
    if metadata.get("tools") is not None and not isinstance(metadata["tools"], (list, dict)):
        raise ValueError("invalid CycloneDX metadata.tools")
    tools = metadata.get("tools")
    generator_value = None if tools in (None, [], {}) else tools
    generator, limitations = _declared_or_unknown(generator_value, "metadata.tools", "CycloneDX producer identity is unknown because metadata.tools is absent or empty")
    timestamp = metadata.get("timestamp")
    if timestamp is not None:
        _text(timestamp, "CycloneDX metadata.timestamp")
    created, missing_created = _declared_or_unknown(timestamp, "metadata.timestamp", "CycloneDX creation metadata is unknown because metadata.timestamp is absent")
    limitations.extend(missing_created)
    components = _list(document.get("components", []), "CycloneDX components")
    normalized: list[dict[str, Any]] = []
    ids: list[str] = []
    unimplemented: list[dict[str, Any]] = []
    if "component" in metadata:
        unimplemented.append(_unknown_claim("metadata.component", metadata["component"], "root component metadata is retained but not normalized by this bounded importer"))
    if "services" in document:
        unimplemented.append(_unknown_claim("services", document["services"], "service declarations are retained but not normalized by this bounded importer"))
    compositions = []
    if "compositions" in document:
        compositions = _list(document["compositions"], "CycloneDX compositions")
        for index, composition in enumerate(compositions):
            unimplemented.append(_unknown_claim(f"compositions[{index}]", composition, "composition declarations are retained but not normalized by this bounded importer"))
    for item in components:
        if not isinstance(item, dict):
            raise ValueError("invalid CycloneDX component")
        name, kind = _text(item.get("name"), "CycloneDX component name"), _text(item.get("type"), "CycloneDX component type")
        ref = item.get("bom-ref")
        if ref is not None:
            ref = _text(ref, "CycloneDX bom-ref")
            ids.append(ref)
        identity = "resolved" if ref else "missing-reference"
        if "components" in item:
            unimplemented.append(_unknown_claim(f"components[{len(normalized)}].components", item["components"], "nested component hierarchy is outside this importer boundary"))
        normalized.append({"id": ref, "name": name, "version": item.get("version"), "kind": kind,
                           "identifiers": {key: _clone(item[key]) for key in ("purl", "cpe", "hashes") if key in item},
                           "licenses": _licenses(item.get("licenses")), "identityState": identity})
    tool_inventory = tools if isinstance(tools, dict) else {}
    definition_refs = [
        *_cyclonedx_definition_refs([metadata.get("component"), *components], "components"),
        *_cyclonedx_definition_refs(document.get("services"), "services"),
        *_cyclonedx_definition_refs(compositions),
        *_cyclonedx_definition_refs(tool_inventory.get("components"), "components"),
        *_cyclonedx_definition_refs(tool_inventory.get("services"), "services"),
    ]
    duplicate = _duplicates(definition_refs)
    for item in normalized:
        if item["id"] in duplicate:
            item["identityState"] = "duplicate-reference"
    if duplicate:
        limitations.append("duplicate CycloneDX bom-ref values are ambiguous")
    known = set(ids) - duplicate
    dependencies = _list(document.get("dependencies", []), "CycloneDX dependencies")
    relations: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    graph_refs: set[str] = set()
    for dependency_index, item in enumerate(dependencies):
        if not isinstance(item, dict):
            raise ValueError("invalid CycloneDX dependency")
        ref = _text(item.get("ref"), "CycloneDX dependency ref")
        graph_refs.add(ref)
        targets = _references(item.get("dependsOn", []), "CycloneDX dependsOn")
        for target in targets:
            relations.append(_edge(ref, target, "DEPENDS_ON", known, duplicate, seen))
        if "provides" in item:
            provides = _references(item["provides"], "CycloneDX provides")
            unimplemented.append(_unknown_claim(f"dependencies[{dependency_index}].provides", provides, "provided-service references are retained but not normalized by this bounded importer"))
    for item in normalized:
        if item["id"] and item["id"] not in graph_refs:
            limitations.append(f"dependency graph is opaque for component {item['id']}")
    limitations.extend(f"{claim['field']}: {claim['reason']}" for claim in unimplemented)
    identity = {"id": document.get("serialNumber"), "name": metadata.get("component", {}).get("name") if isinstance(metadata.get("component"), dict) else None}
    return ({"format": "CycloneDX", "specVersion": "1.6", "documentRevision": {"value": revision, "provenance": revision_provenance},
             "identity": identity, "generator": generator, "created": created, "unimplementedClaims": unimplemented}, normalized, relations, limitations)


def _spdx(document: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    if document.get("spdxVersion") != "SPDX-2.3":
        raise NotImplementedError("unsupported SPDX version")
    document_id = document.get("SPDXID")
    if document_id != "SPDXRef-DOCUMENT":
        raise ValueError("invalid SPDX document ID")
    name, namespace = _text(document.get("name"), "SPDX document name"), _text(document.get("documentNamespace"), "SPDX document namespace")
    creation = document.get("creationInfo")
    if creation is not None and not isinstance(creation, dict):
        raise ValueError("invalid SPDX creationInfo")
    creation = creation or {}
    if creation.get("creators") is not None:
        creators = _references(creation["creators"], "SPDX creationInfo.creators")
        if not creators:
            raise ValueError("invalid SPDX creationInfo.creators")
    creators_value = creation.get("creators")
    generator, limitations = _declared_or_unknown(creators_value, "creationInfo.creators", "SPDX producer identity is unknown because creationInfo.creators is absent")
    created_value = creation.get("created")
    if created_value is not None:
        _text(created_value, "SPDX creationInfo.created")
    created, missing_created = _declared_or_unknown(created_value, "creationInfo.created", "SPDX creation metadata is unknown because creationInfo.created is absent")
    limitations.extend(missing_created)
    packages = _list(document.get("packages", []), "SPDX packages")
    normalized: list[dict[str, Any]] = []
    ids: list[str] = []
    for item in packages:
        if not isinstance(item, dict):
            raise ValueError("invalid SPDX package")
        package_id = item.get("SPDXID")
        if not isinstance(package_id, str) or not _SPDX_ID.fullmatch(package_id):
            raise ValueError("invalid SPDX package ID")
        ids.append(package_id)
        normalized.append({"id": package_id, "name": _text(item.get("name"), "SPDX package name"),
                           "version": item.get("versionInfo"), "kind": "package",
                           "identifiers": {key: _clone(item[key]) for key in ("checksums", "externalRefs", "packageVerificationCode", "filesAnalyzed") if key in item},
                           "licenses": {key: _clone(item[key]) for key in ("licenseConcluded", "licenseDeclared") if key in item},
                           "identityState": "resolved"})
    duplicate = _duplicates(ids)
    if duplicate:
        limitations.append("duplicate SPDX package IDs are ambiguous")
    known = set(ids)
    if document_id in known:
        duplicate.add(document_id)
        limitations.append("SPDX package ID reuses the document ID")
    known.add(document_id)
    unsupported_ids: list[str] = []
    for field in ("files", "snippets"):
        entries = _list(document.get(field, []), f"SPDX {field}")
        if entries:
            limitations.append(f"SPDX {field} are outside the normalized inventory")
        for entry in entries:
            ref = entry.get("SPDXID") if isinstance(entry, dict) else None
            if isinstance(ref, str) and _SPDX_ID.fullmatch(ref):
                unsupported_ids.append(ref)
    ambiguous_unsupported = _duplicates(unsupported_ids) | known.intersection(unsupported_ids)
    if ambiguous_unsupported:
        duplicate.update(ambiguous_unsupported)
        limitations.append("duplicate SPDX file or snippet IDs are ambiguous")
    known.difference_update(duplicate)
    for item in normalized:
        if item["id"] in duplicate:
            item["identityState"] = "duplicate-reference"
    relations: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    spdx_relationships = _list(document.get("relationships", []), "SPDX relationships")
    for item in spdx_relationships:
        if not isinstance(item, dict):
            raise ValueError("invalid SPDX relationship")
        source = _text(item.get("spdxElementId"), "SPDX relationship source")
        target = _text(item.get("relatedSpdxElement"), "SPDX relationship target")
        kind = _text(item.get("relationshipType"), "SPDX relationship type")
        relations.append(_edge(source, target, kind, known, duplicate, seen))
    document_describes = _references(document.get("documentDescribes", []), "SPDX documentDescribes")
    for target in document_describes:
        relations.append(_edge(document_id, target, "DESCRIBES", known, duplicate, seen))
    if packages and not any(edge["relationship"] == "DEPENDS_ON" for edge in relations):
        limitations.append("SPDX dependency graph is absent or opaque for imported packages")
    return ({"format": "SPDX", "specVersion": "2.3", "identity": {"id": document_id, "name": name, "namespace": namespace},
             "generator": generator, "created": created, "documentDescribes": document_describes}, normalized, relations, limitations)


def _binding(declared: Any, artifact_path: os.PathLike[str] | str | None) -> dict[str, Any]:
    if declared is not None and not isinstance(declared, dict):
        raise ValueError("declared artifact/build binding must be an object")
    subjects = declared.get("subjects") if declared else None
    link = {"status": "UNKNOWN", "reason": "no unique trustworthy SBOM-to-artifact mapping was supplied"}
    if isinstance(subjects, list) and len(subjects) == 1 and isinstance(subjects[0], str) and subjects[0].strip():
        link = {"status": "DECLARED", "subject": subjects[0], "reason": "caller declaration only; not trusted provenance"}
    elif isinstance(subjects, list) and len(subjects) == 1 and isinstance(subjects[0], str):
        link = {"status": "UNKNOWN", "reason": "declared artifact subject is blank; it cannot identify an artifact"}
    result: dict[str, Any] = {"declared": _clone(declared), "artifactLink": link,
                              "artifactByteVerification": {"status": "UNKNOWN", "reason": "no local artifact bytes accepted"},
                              "javaV1Compatibility": {"status": "NOT_EVALUATED", "reason": "optional compatibility path only"}}
    expected = declared.get("artifactSha256") if declared else None
    if expected is not None and (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
        raise ValueError("invalid declared artifactSha256")
    if artifact_path is not None:
        path = Path(artifact_path)
        if not path.is_file() or path.stat().st_size > MAX_ARTIFACT_BYTES:
            raise ValueError("artifact is unavailable or exceeds 2 GiB limit")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
        actual = digest.hexdigest()
        result["artifactByteVerification"] = {"status": "VERIFIED" if expected == actual else "MISMATCH" if expected else "UNKNOWN",
                                                "actualSha256": actual, "expectedSha256": expected,
                                                "reason": "verifies supplied local bytes only; not SBOM truth or provenance"}
    if declared and isinstance(declared.get("javaV1"), dict):
        result["javaV1Compatibility"] = {"status": "DECLARED", "reason": "caller supplied Java-v1 compatibility metadata; not required by this schema"}
    return result


def import_bytes(raw: bytes, *, declared_binding: dict[str, Any] | None = None,
                 artifact_path: os.PathLike[str] | str | None = None) -> dict[str, Any]:
    """Import one bounded SBOM document without asserting its completeness."""
    document = _load(raw)
    if document.get("bomFormat") == "CycloneDX":
        source, components, relationships, limitations = _cyclonedx(document)
    elif "spdxVersion" in document:
        source, components, relationships, limitations = _spdx(document)
    else:
        raise NotImplementedError("unsupported SBOM format")
    if len(components) + len(relationships) > MAX_RECORDS:
        raise ValueError("SBOM exceeds record limit")
    binding = _binding(declared_binding, artifact_path)
    status = _status(components, relationships, limitations)
    limitations.extend(["raw licenses are producer claims", "SBOM inventory does not assert CVEs, runtime execution, reachability, exploitability, package truth, or trusted provenance"])
    result = {"schema": SCHEMA, "importer": IMPORTER, "status": status,
              "source": source, "provenance": {"inputSha256": hashlib.sha256(raw).hexdigest(), "inputBytes": len(raw), "sourceSchema": source["format"] + " " + source["specVersion"]},
              "components": components, "relationships": relationships,
              "counts": {"components": len(components), "relationships": len(relationships)}, "limitations": limitations,
              "artifactBinding": binding, "securityAssessment": {"status": "UNKNOWN", "reason": "inventory import does not perform vulnerability assessment"}}
    return result


def import_file(path: os.PathLike[str] | str, **kwargs: Any) -> dict[str, Any]:
    source = Path(path)
    if not source.is_file() or source.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("input is unavailable or exceeds 10 MiB limit")
    return import_bytes(source.read_bytes(), **kwargs)
