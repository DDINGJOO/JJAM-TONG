"""Read-only, explicitly configured log and SBOM input selection.

The configuration is a local operator declaration.  It neither authenticates a
caller nor makes a configured build claim true: the inherited runtime verifier
still establishes the selected build and source/index reference.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path, PurePosixPath

from jjamtong.tools.log_evidence import correlate, normalize_export
from jjamtong.tools.sbom_evidence import select_evidence
from .runtime import MAX_CONFIG_BYTES, SourceRuntimeWorkspace

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_CAPTURED_INPUTS = 4
MAX_CAPTURED_INPUT_BYTES = 4 * MAX_INPUT_BYTES
MAX_EVIDENCE_JSON_DEPTH = 64
MAX_SBOM_PAGE_LIMIT = 100
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_TRACE = re.compile(r"[0-9a-fA-F]{32}\Z")
_SCHEMA = "jjamtong.service-evidence-inputs.v1"
_SYSTEM_PATH_ALIASES = {Path("/tmp"), Path("/var")}


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("non-finite JSON number")


def _json_bytes(value):
    try:
        return json.loads(value.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_constant)
    except RecursionError:
        raise ValueError("Evidence JSON nesting exceeds parser budget") from None


def _json_depth(value, depth=0):
    if depth > MAX_EVIDENCE_JSON_DEPTH:
        raise ValueError("Evidence JSON nesting exceeds parser budget")
    if isinstance(value, dict):
        for item in value.values():
            _json_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _json_depth(item, depth + 1)


def _captured_input_name(value):
    """Return a raw canonical POSIX publication name, never a local path."""
    if not isinstance(value, str) or not value or value != value.strip() or "\\" in value:
        raise ValueError("Invalid evidence inputs configuration")
    path = PurePosixPath(value)
    if (path.is_absolute() or any(part in ("", ".", "..") for part in value.split("/"))
            or path.as_posix() != value):
        raise ValueError("Invalid evidence inputs configuration")
    return value


class EvidenceInputsWorkspace(SourceRuntimeWorkspace):
    """Source/runtime workspace augmented by startup-snapshotted evidence input."""

    def __init__(self, source_workspace, config=None, store=None, evidence_inputs_config=None, *, evidence_bindings=None):
        super().__init__(source_workspace, config, store)
        self.evidence_bindings = self._load_evidence_config(evidence_inputs_config) if evidence_bindings is None else evidence_bindings

    @classmethod
    def from_bytes(cls, source_workspace, config_payload_or_none, store=None, *,
                   evidence_config_payload=None, input_bytes=None):
        """Return a complete facade from captured source/runtime/evidence inputs."""
        if evidence_config_payload is None:
            if input_bytes not in (None, {}):
                raise ValueError("Evidence input bytes require configuration")
            bindings = {}
        else:
            bindings = cls.bindings_from_bytes(evidence_config_payload, input_bytes)
        workspace = cls.__new__(cls)
        workspace._initialize(source_workspace, cls._load_config_bytes(config_payload_or_none), store)
        workspace.evidence_bindings = bindings
        return workspace

    @classmethod
    def _captured_config(cls, config_bytes):
        """Validate the v2-captured form while retaining v1's path loader."""
        if type(config_bytes) is not bytes or len(config_bytes) > MAX_CONFIG_BYTES:
            raise ValueError("Invalid evidence inputs configuration")
        try:
            raw = _json_bytes(config_bytes)
            _json_depth(raw)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("Invalid evidence inputs configuration") from error
        if (not isinstance(raw, dict) or set(raw) != {"schema", "bindings"}
                or raw.get("schema") != _SCHEMA or not isinstance(raw["bindings"], list)
                or len(raw["bindings"]) > 2):
            raise ValueError("Invalid evidence inputs configuration")
        bindings, paths = {}, []
        for item in raw["bindings"]:
            if (not isinstance(item, dict) or set(item) - {"version", "ref", "logs", "sbom"}
                    or set(item) < {"version", "ref"}):
                raise ValueError("Invalid evidence inputs configuration")
            version = item.get("version")
            if version not in ("current", "baseline") or version in bindings or not cls._ref(item.get("ref")):
                raise ValueError("Invalid evidence inputs configuration")
            binding = {"ref": dict(item["ref"])}
            for name, keys in (("logs", {"input", "tenant", "source", "telemetryConfigSha256"}),
                               ("sbom", {"input", "documentSha256", "artifactSha256"})):
                if name not in item:
                    continue
                value = item[name]
                if (not isinstance(value, dict) or set(value) != keys
                        or not all(isinstance(value.get(key), str) and value[key] for key in keys)):
                    raise ValueError("Invalid evidence inputs configuration")
                input_name = _captured_input_name(value["input"])
                if name == "logs" and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value["tenant"])
                                       or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value["source"])
                                       or not _SHA256.fullmatch(value["telemetryConfigSha256"])):
                    raise ValueError("Invalid evidence inputs configuration")
                if name == "sbom" and (not _SHA256.fullmatch(value["documentSha256"])
                                       or not _SHA256.fullmatch(value["artifactSha256"])):
                    raise ValueError("Invalid evidence inputs configuration")
                binding[name] = {key: value[key] for key in keys if key != "input"}
                binding[name]["input"] = input_name
                if input_name not in paths:
                    paths.append(input_name)
            bindings[version] = binding
        if len(paths) > MAX_CAPTURED_INPUTS:
            raise ValueError("Invalid evidence inputs configuration")
        return bindings, tuple(paths)

    @classmethod
    def evidence_input_paths(cls, config_bytes):
        """List validated, unique raw v2 publication input names in config order."""
        return cls._captured_config(config_bytes)[1]

    @classmethod
    def bindings_from_bytes(cls, config_bytes, input_bytes):
        """Build existing bindings from immutable published bytes, without path I/O."""
        bindings, paths = cls._captured_config(config_bytes)
        if not isinstance(input_bytes, dict) or set(input_bytes) != set(paths):
            raise ValueError("Invalid evidence input bytes")
        total = 0
        for name in paths:
            value = input_bytes[name]
            if type(value) is not bytes or len(value) > MAX_INPUT_BYTES:
                raise ValueError("Invalid evidence input bytes")
            total += len(value)
        if total > MAX_CAPTURED_INPUT_BYTES:
            raise ValueError("Invalid evidence input bytes")
        for binding in bindings.values():
            for name in ("logs", "sbom"):
                if name in binding:
                    input_name = binding[name].pop("input")
                    binding[name]["bytes"] = input_bytes[input_name]
        return bindings

    @staticmethod
    def _input_path(base, value):
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError("invalid input")
        supplied = Path(value)
        path = supplied if supplied.is_absolute() else base / supplied
        for parent in (path, *path.parents):
            # macOS maps these fixed OS-owned compatibility names; every other
            # link in the declared file ancestry is rejected.
            if parent.is_symlink() and parent not in _SYSTEM_PATH_ALIASES:
                raise ValueError("Invalid evidence inputs configuration")
        return path

    @classmethod
    def _snapshot(cls, path):
        try:
            return cls._read(path, MAX_INPUT_BYTES)
        except (OSError, ValueError):
            return None

    @staticmethod
    def _ref(value):
        return (isinstance(value, dict) and set(value) == {"runId", "indexSha256"}
                and isinstance(value.get("runId"), str) and bool(value["runId"])
                and isinstance(value.get("indexSha256"), str) and bool(_SHA256.fullmatch(value["indexSha256"])))

    @classmethod
    def _load_evidence_config(cls, config):
        if config is None:
            return {}
        try:
            path = Path(config)
            for parent in (path, *path.parents):
                if parent.is_symlink() and parent not in _SYSTEM_PATH_ALIASES:
                    raise ValueError("symlink config")
            raw = _json_bytes(cls._read(path, MAX_CONFIG_BYTES))
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Invalid evidence inputs configuration") from error
        if not isinstance(raw, dict) or set(raw) != {"schema", "bindings"} or raw.get("schema") != _SCHEMA or not isinstance(raw["bindings"], list):
            raise ValueError("Invalid evidence inputs configuration")
        bindings = {}
        for item in raw["bindings"]:
            if not isinstance(item, dict) or set(item) - {"version", "ref", "logs", "sbom"} or set(item) < {"version", "ref"}:
                raise ValueError("Invalid evidence inputs configuration")
            version = item.get("version")
            if version not in ("current", "baseline") or version in bindings or not cls._ref(item.get("ref")):
                raise ValueError("Invalid evidence inputs configuration")
            entry = {"ref": dict(item["ref"])}
            for name, keys in (("logs", {"input", "tenant", "source", "telemetryConfigSha256"}),
                               ("sbom", {"input", "documentSha256", "artifactSha256"})):
                if name not in item:
                    continue
                value = item[name]
                if not isinstance(value, dict) or set(value) != keys or not all(isinstance(value.get(key), str) and value[key] for key in keys):
                    raise ValueError("Invalid evidence inputs configuration")
                if name == "logs" and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value["tenant"])
                                       or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value["source"])
                                       or not _SHA256.fullmatch(value["telemetryConfigSha256"])):
                    raise ValueError("Invalid evidence inputs configuration")
                if name == "sbom" and (not _SHA256.fullmatch(value["documentSha256"]) or not _SHA256.fullmatch(value["artifactSha256"])):
                    raise ValueError("Invalid evidence inputs configuration")
                entry[name] = {key: value[key] for key in keys if key != "input"}
                entry[name]["bytes"] = cls._snapshot(cls._input_path(path.parent, value["input"]))
            bindings[version] = entry
        return bindings

    @staticmethod
    def _logs_empty(status, reasons, limit, offset, scope="BUILD"):
        return {"status": status, "scope": scope, "reasons": reasons, "items": [], "totalMatches": 0,
                "offset": offset, "limit": limit, "hasMore": False}

    @staticmethod
    def _sbom_empty(status, reasons, component_limit=20, component_offset=0,
                    relationship_limit=20, relationship_offset=0):
        return {"status": status, "scope": "BUILD", "reasons": reasons, "componentCount": 0,
                "relationshipCount": 0, "components": [], "relationships": [],
                "componentPage": {"total": 0, "filterCount": 0, "offset": component_offset,
                                  "limit": component_limit, "hasMore": False},
                "relationshipPage": {"total": 0, "offset": relationship_offset,
                                     "limit": relationship_limit, "hasMore": False},
                "detail": None}

    @staticmethod
    def _sbom_component(component):
        """Expose only literal, inventory-safe component fields to consumers."""
        result = {key: component[key] for key in ("id", "name", "version", "identityState") if key in component}
        identifiers = component.get("identifiers", {})
        if not isinstance(identifiers, dict):
            raise ValueError("Invalid SBOM identifiers")
        purl = identifiers.get("purl")
        if purl is not None:
            if not isinstance(purl, str):
                raise ValueError("Invalid SBOM purl")
            result["purl"] = purl
        return result

    @staticmethod
    def _sbom_relationship(relationship):
        return {key: relationship[key] for key in ("from", "to", "relationship", "state")}

    @staticmethod
    def _log_item(record):
        result = {key: record[key] for key in ("timestampUnixNano", "timestampSource") if key in record}
        result["severity"] = record.get("severity", {"number": 0, "class": "unspecified"})
        result["context"] = record.get("context", {"state": "missing"})
        resource = record.get("resource", {})
        allowed = {key: resource[key] for key in ("repository", "revision", "build", "module", "artifactSha256", "configSha256", "serviceName") if key in resource}
        if allowed:
            result["resource"] = allowed
        return result

    def evidence_inputs(self, params):
        self.source_workspace._params(params, ("endpoint_id", "method_id", "version", "match", "trace_id", "limit", "offset",
                                               "sbom_q", "sbom_offset", "sbom_limit", "sbom_component_id",
                                               "sbom_relationship_offset", "sbom_relationship_limit"))
        trace_id = params.get("trace_id")
        if trace_id is not None and (not isinstance(trace_id, str) or not _TRACE.fullmatch(trace_id) or int(trace_id, 16) == 0):
            raise ValueError("Invalid trace ID")
        log_scope = "TRACE" if trace_id is not None else "BUILD"
        sbom_keys = {"sbom_q", "sbom_offset", "sbom_limit", "sbom_component_id",
                     "sbom_relationship_offset", "sbom_relationship_limit"}
        selection_params = {key: value for key, value in params.items() if key not in {"trace_id", *sbom_keys}}
        snapshot, _method, selection, _basis, unresolved = self._selection(selection_params)
        limit = self.source_workspace._number(params, "limit", 20, 1, 100)
        offset = self.source_workspace._number(params, "offset", 0, 0, 1000)
        sbom_limit = self.source_workspace._number(params, "sbom_limit", 20, 1, MAX_SBOM_PAGE_LIMIT)
        sbom_offset = self.source_workspace._number(params, "sbom_offset", 0, 0, 100000)
        relationship_limit = self.source_workspace._number(params, "sbom_relationship_limit", 20, 1, MAX_SBOM_PAGE_LIMIT)
        relationship_offset = self.source_workspace._number(params, "sbom_relationship_offset", 0, 0, 100000)
        sbom_query = params.get("sbom_q", "")
        component_id = params.get("sbom_component_id")
        result = {"snapshotVersion": snapshot.version, "snapshotIdentity": snapshot.identity(), "selection": selection,
                  "logs": self._logs_empty("NOT_CONFIGURED", ["EVIDENCE_INPUTS_NOT_CONFIGURED"], limit, offset, log_scope),
                  "sbom": self._sbom_empty("NOT_CONFIGURED", ["EVIDENCE_INPUTS_NOT_CONFIGURED"], sbom_limit, sbom_offset, relationship_limit, relationship_offset),
                  "limitations": ["Log metadata and trace context do not prove the emitting method or causation.", "SBOM is build-scoped inventory, not trace execution or vulnerability evidence."]}
        entry = self.evidence_bindings.get(snapshot.version)
        if not entry:
            return result
        if "logs" in entry:
            result["logs"] = self._logs_empty("UNRESOLVED", ["RUNTIME_BINDING_NOT_CONFIGURED"], limit, offset, log_scope)
        if "sbom" in entry:
            result["sbom"] = self._sbom_empty("UNRESOLVED", ["RUNTIME_BINDING_NOT_CONFIGURED"], sbom_limit, sbom_offset, relationship_limit, relationship_offset)
        if unresolved:
            for value in (result["logs"], result["sbom"]):
                if value["status"] != "NOT_CONFIGURED": value["reasons"] = [unresolved]
            return result
        verified, reasons = self._verify(snapshot.version)
        if not verified:
            for value in (result["logs"], result["sbom"]):
                if value["status"] != "NOT_CONFIGURED": value["reasons"] = reasons
            return result
        exact_ref = {"runId": verified["ref"].run_id, "indexSha256": verified["ref"].index_sha256}
        if entry["ref"] != exact_ref:
            for value in (result["logs"], result["sbom"]):
                if value["status"] != "NOT_CONFIGURED": value["reasons"] = ["RUNTIME_BINDING_MISMATCH"]
            return result
        result.update(buildIdentity=verified["identity"], ref=exact_ref)
        trace_observed = False
        if trace_id is not None:
            trace_result = self.runtime_trace({key: value for key, value in params.items()
                                               if key not in {"limit", "offset", *sbom_keys}})
            trace_observed = trace_result.get("availability") != "UNRESOLVED" and "trace" in trace_result
        if "logs" in entry:
            log = entry["logs"]
            if log["tenant"] != verified["binding"]["tenant"]:
                result["logs"] = self._logs_empty("UNRESOLVED", ["COLLECTION_SCOPE_MISMATCH"], limit, offset, log_scope)
            elif log["bytes"] is None:
                result["logs"] = self._logs_empty("UNRESOLVED", ["EVIDENCE_INPUT_UNAVAILABLE"], limit, offset, log_scope)
            elif trace_id is not None and not trace_observed:
                result["logs"] = self._logs_empty("UNRESOLVED", ["TRACE_NOT_OBSERVED_FOR_SELECTION"], limit, offset, log_scope)
            else:
                try:
                    normalized = normalize_export(_json_bytes(log["bytes"]), collection_scope={"tenant": log["tenant"], "source": log["source"]})
                    correlated = correlate(normalized.get("records", []), {"tenant": log["tenant"], "source": log["source"], "buildIdentity": verified["identity"], "telemetryConfigSha256": log["telemetryConfigSha256"], **({"traceId": trace_id} if trace_id else {})})
                    status = correlated["status"]
                    if normalized.get("status") in {"PARTIAL", "ERROR"} and status == "MATCHED": status = "PARTIAL"
                    matches = correlated.get("matches", [])
                    result["logs"] = {"status": status, "scope": "TRACE" if trace_id else "BUILD", "reasons": sorted(set(normalized.get("reasons", [])) | set(correlated.get("reasons", []))), "normalizationStatus": normalized.get("status"), "items": [self._log_item(item) for item in matches[offset:offset + limit]], "totalMatches": len(matches), "offset": offset, "limit": limit, "hasMore": offset + limit < len(matches)}
                except (UnicodeDecodeError, ValueError, json.JSONDecodeError, RecursionError):
                    result["logs"] = self._logs_empty("UNRESOLVED", ["EVIDENCE_INPUT_MALFORMED"], limit, offset, log_scope)
        if "sbom" in entry:
            sbom = entry["sbom"]
            if sbom["artifactSha256"] != verified["identity"]["artifactSha256"]:
                result["sbom"] = self._sbom_empty("UNRESOLVED", ["CONFIGURED_ARTIFACT_MISMATCH"], sbom_limit, sbom_offset, relationship_limit, relationship_offset)
            elif sbom["bytes"] is None:
                result["sbom"] = self._sbom_empty("UNRESOLVED", ["EVIDENCE_INPUT_UNAVAILABLE"], sbom_limit, sbom_offset, relationship_limit, relationship_offset)
            else:
                try:
                    selected = select_evidence(_json_bytes(sbom["bytes"]), document_sha256=sbom["documentSha256"], artifact_sha256=verified["identity"]["artifactSha256"])
                    if any(component[key] is not None and not isinstance(component[key], str) for component in selected["components"]
                           for key in ("id", "name", "version", "purl", "identityState") if key in component):
                        raise ValueError("Invalid SBOM projected field")
                    components = [self._sbom_component(component) for component in selected["components"]]
                    query = sbom_query.casefold()
                    filtered = [component for component in components if not query or any(
                        query in value.casefold() for value in (component.get("id"), component.get("name"), component.get("version"), component.get("purl"))
                        if isinstance(value, str))]
                    page = filtered[sbom_offset:sbom_offset + sbom_limit]
                    detail = None
                    incident = []
                    if component_id is not None:
                        matches = [component for component in components if component.get("id") == component_id]
                        if not matches:
                            detail = {"status": "UNRESOLVED", "reasons": ["SBOM_COMPONENT_ID_UNKNOWN"], "component": None}
                        elif len(matches) != 1:
                            detail = {"status": "UNRESOLVED", "reasons": ["SBOM_COMPONENT_ID_AMBIGUOUS"], "component": None}
                        else:
                            detail = {"status": selected["status"], "reasons": list(selected["reasons"]), "component": matches[0]}
                            incident = [self._sbom_relationship(relationship) for relationship in selected["relationships"]
                                        if relationship["from"] == component_id or relationship["to"] == component_id]
                    relationship_page = incident[relationship_offset:relationship_offset + relationship_limit]
                    value = {"status": selected["status"], "scope": "BUILD", "reasons": selected["reasons"],
                             "componentCount": len(components), "relationshipCount": len(selected["relationships"]),
                             "components": page, "relationships": relationship_page,
                             "componentPage": {"total": len(components), "filterCount": len(filtered), "offset": sbom_offset,
                                               "limit": sbom_limit, "hasMore": sbom_offset + sbom_limit < len(filtered)},
                             "relationshipPage": {"total": len(incident), "offset": relationship_offset,
                                                  "limit": relationship_limit, "hasMore": relationship_offset + relationship_limit < len(incident)},
                             "detail": detail}
                    if selected.get("provenance") is not None:
                        provenance = selected["provenance"]
                        value["provenance"] = {key: provenance[key] for key in ("documentSha256", "documentBytes", "sourceSchema", "artifactSha256") if key in provenance}
                    result["sbom"] = value
                except (UnicodeDecodeError, ValueError, json.JSONDecodeError, RecursionError):
                    result["sbom"] = self._sbom_empty("UNRESOLVED", ["EVIDENCE_INPUT_MALFORMED"], sbom_limit, sbom_offset, relationship_limit, relationship_offset)
        return result
