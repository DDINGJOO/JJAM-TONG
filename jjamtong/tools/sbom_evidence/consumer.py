"""Read-only selection of one already-normalized SBOM evidence record.

This module deliberately consumes the importer contract instead of parsing SBOM
formats again.  A caller must bind both the imported document bytes and the
local artifact bytes by SHA-256; package names, document identity, tags, and
optional Java-v1 metadata are never selection keys.
"""
from __future__ import annotations

import copy
import re
from typing import Any


_SCHEMA = "jjamtong.sbom-evidence.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SUPPORTED_SOURCES = {("CycloneDX", "1.6"), ("SPDX", "2.3")}
_KNOWN_RECORD_STATUSES = {"ACCEPTED", "PARTIAL"}

# The v1 importer adds these notices after deriving the normalization status.
_UNCONDITIONAL_IMPORT_NOTICES = [
    "raw licenses are producer claims",
    "SBOM inventory does not assert CVEs, runtime execution, reachability, exploitability, package truth, or trusted provenance",
]


def _unresolved(*reasons: str) -> dict[str, Any]:
    return {"status": "UNRESOLVED", "reasons": list(reasons), "provenance": None,
            "components": [], "relationships": []}


def _sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256.fullmatch(value))


def _source_claim_is_shaped(claim: Any, value_types: tuple[type, ...]) -> bool:
    if not isinstance(claim, dict):
        return False
    status, value = claim.get("status"), claim.get("value")
    if status == "UNKNOWN":
        return value is None
    if status != "DECLARED" or not isinstance(value, value_types):
        return False
    return bool(value.strip() if isinstance(value, str) else value)


def _facts_are_shaped(components: Any, relationships: Any) -> bool:
    if not isinstance(components, list) or not isinstance(relationships, list):
        return False
    for component in components:
        if not isinstance(component, dict) or not isinstance(component.get("name"), str):
            return False
        if not isinstance(component.get("identityState"), str) or component["identityState"] not in {"resolved", "missing-reference", "duplicate-reference"}:
            return False
    for relationship in relationships:
        if not isinstance(relationship, dict):
            return False
        if not all(isinstance(relationship.get(key), str) and relationship[key] for key in ("from", "to", "relationship")):
            return False
        if not isinstance(relationship.get("state"), str) or relationship["state"] not in {"resolved", "ambiguous-reference", "dangling-reference", "duplicate-claim"}:
            return False
    return True


def select_evidence(normalized: Any, *, document_sha256: Any, artifact_sha256: Any) -> dict[str, Any]:
    """Select exact imported evidence without promoting inventory claims.

    ``MATCHED`` is possible only for a complete imported record with an exact
    document digest and a uniquely declared artifact whose supplied local bytes
    were verified against the same artifact digest.  A valid but partial record
    returns ``PARTIAL`` together with its normalized, explicitly-stateful facts.
    Everything else fails closed as ``UNRESOLVED``.
    """
    if not _sha256(document_sha256) or not _sha256(artifact_sha256):
        return _unresolved("selector documentSha256 and artifactSha256 must be lowercase SHA-256 digests")
    if not isinstance(normalized, dict) or normalized.get("schema") != _SCHEMA:
        return _unresolved("normalized SBOM schema is missing or unsupported")

    provenance = normalized.get("provenance")
    source = normalized.get("source")
    binding = normalized.get("artifactBinding")
    components = normalized.get("components")
    relationships = normalized.get("relationships")
    if not isinstance(provenance, dict) or not isinstance(source, dict) or not isinstance(binding, dict):
        return _unresolved("normalized SBOM provenance, source, or artifact binding is malformed")
    if provenance.get("inputSha256") != document_sha256 or not _sha256(provenance.get("inputSha256")):
        return _unresolved("selector documentSha256 does not match imported input bytes")
    if (not isinstance(source.get("format"), str) or not isinstance(source.get("specVersion"), str)
            or (source["format"], source["specVersion"]) not in _SUPPORTED_SOURCES):
        return _unresolved("normalized SBOM source format or version is unsupported")
    generator, created = source.get("generator"), source.get("created")
    if not _source_claim_is_shaped(generator, (list, dict)) or not _source_claim_is_shaped(created, (str,)):
        return _unresolved("normalized SBOM source generator or creation metadata is malformed")
    if (isinstance(provenance.get("inputBytes"), bool) or not isinstance(provenance.get("inputBytes"), int)
            or provenance["inputBytes"] < 0
            or provenance.get("sourceSchema") != source["format"] + " " + source["specVersion"]):
        return _unresolved("normalized SBOM provenance fields are malformed")
    if not _facts_are_shaped(components, relationships):
        return _unresolved("normalized component or relationship facts are malformed")

    declared = binding.get("declared")
    link = binding.get("artifactLink")
    byte_verification = binding.get("artifactByteVerification")
    if not isinstance(declared, dict) or declared.get("artifactSha256") != artifact_sha256:
        return _unresolved("selector artifactSha256 does not match the declared artifact binding")
    subjects = declared.get("subjects")
    if (not isinstance(subjects, list) or len(subjects) != 1 or not isinstance(subjects[0], str) or not subjects[0].strip()
            or not isinstance(link, dict) or link.get("status") != "DECLARED" or link.get("subject") != subjects[0]):
        return _unresolved("artifact binding has no unique declared subject")
    if not isinstance(byte_verification, dict) or byte_verification.get("status") != "VERIFIED":
        return _unresolved("local artifact bytes were not verified")
    if byte_verification.get("expectedSha256") != artifact_sha256 or byte_verification.get("actualSha256") != artifact_sha256:
        return _unresolved("verified local artifact bytes do not match selector artifactSha256")

    record_status = normalized.get("status")
    if not isinstance(record_status, str) or record_status not in _KNOWN_RECORD_STATUSES:
        return _unresolved("normalized SBOM status is unsupported")
    limitations = normalized.get("limitations")
    if not isinstance(limitations, list) or not all(isinstance(reason, str) and reason.strip() for reason in limitations):
        return _unresolved("normalized SBOM limitations are malformed")
    has_incomplete_facts = (
        any(component["identityState"] != "resolved" for component in components)
        or any(relationship["state"] != "resolved" for relationship in relationships)
    )
    if record_status == "ACCEPTED" and (generator["status"] == "UNKNOWN" or created["status"] == "UNKNOWN"):
        return _unresolved("accepted normalized SBOM contradicts unknown source metadata")
    if record_status == "ACCEPTED" and has_incomplete_facts:
        return _unresolved("accepted normalized SBOM contradicts partial component or relationship facts")
    if record_status == "ACCEPTED" and limitations != _UNCONDITIONAL_IMPORT_NOTICES:
        return _unresolved("accepted normalized SBOM contradicts document-specific import limitations")

    selected_provenance = {
        "documentSha256": document_sha256,
        "documentBytes": provenance.get("inputBytes"),
        "sourceSchema": provenance.get("sourceSchema"),
        "artifactSha256": artifact_sha256,
        "artifactSubject": link["subject"],
        "artifactByteVerification": copy.deepcopy(byte_verification),
    }
    result_status = "PARTIAL" if record_status == "PARTIAL" or has_incomplete_facts else "MATCHED"
    reasons = copy.deepcopy(limitations) if result_status == "PARTIAL" else []
    if result_status == "PARTIAL" and not reasons:
        reasons = ["imported SBOM retains partial source, component, or relationship facts"]
    return {"status": result_status, "reasons": reasons, "provenance": selected_provenance,
            "components": copy.deepcopy(components), "relationships": copy.deepcopy(relationships)}
