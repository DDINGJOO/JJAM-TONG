"""Local OTLP/HTTP JSON log metadata normalization.

This module accepts only an ExportLogsServiceRequest-shaped object.  It never
retains log bodies, arbitrary attributes, exceptions, request details, or raw
rejected input.  A collection scope may be supplied outside the untrusted OTLP
payload; it is provenance metadata, not authentication or authorization.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from jjamtong.tools.method_evidence.evidence import HEX64, IDENTIFIER, RESOURCE_KEYS, build_identity

MAX_DOCUMENT_BYTES = 1 * 1024 * 1024
MAX_RECORDS = 1_000
MAX_RESOURCE_VALUE_BYTES = 512
MAX_SERVICE_NAME_BYTES = 256
MAX_UINT64 = (1 << 64) - 1
_HEX = re.compile(r"^[0-9a-fA-F]+$")
_RESOURCE_FIELDS = {value: key for key, value in RESOURCE_KEYS.items()}
_KNOWN_RESOURCE_ATTRIBUTES = set(_RESOURCE_FIELDS) | {"service.name"}


def _safe_string(value, maximum):
    return (isinstance(value, str) and 0 < len(value.encode("utf-8")) <= maximum
            and not any(ord(character) < 32 or ord(character) == 127 for character in value))


def _attribute_strings(raw):
    """Return only valid string attributes, without retaining unallowlisted values."""
    if raw is None:
        return {}, None
    if not isinstance(raw, list):
        return {}, "INVALID_RESOURCE_ATTRIBUTES"
    values, seen = {}, set()
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            return {}, "INVALID_RESOURCE_ATTRIBUTES"
        key = item["key"]
        if key in seen:
            return {}, "DUPLICATE_RESOURCE_ATTRIBUTE"
        seen.add(key)
    for item in raw:
        key, value = item["key"], item.get("value")
        if key not in _KNOWN_RESOURCE_ATTRIBUTES:
            continue
        maximum = MAX_SERVICE_NAME_BYTES if key == "service.name" else MAX_RESOURCE_VALUE_BYTES
        if (not isinstance(value, dict) or not isinstance(value.get("stringValue"), str)
                or not _safe_string(value["stringValue"], maximum)):
            return {}, "INVALID_RESOURCE_ATTRIBUTE"
        values[key] = value["stringValue"]
    return values, None


def _resource(raw):
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return {}, "INVALID_RESOURCE"
    attributes, reason = _attribute_strings(raw.get("attributes"))
    if reason:
        return {}, reason
    result = {}
    for attribute, field in _RESOURCE_FIELDS.items():
        value = attributes.get(attribute)
        if value is not None:
            result[field] = value
    service = attributes.get("service.name")
    if service is not None:
        result["serviceName"] = service
    return result, None


def _uint64(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None, False
    text = str(value)
    if not text.isascii() or not text.isdecimal():
        return None, False
    number = int(text)
    if number > MAX_UINT64:
        return None, False
    return (None if number == 0 else str(number)), True


def _context(record):
    trace, span = record.get("traceId"), record.get("spanId")
    if trace is None and span is None:
        return {"state": "missing"}
    valid_trace = isinstance(trace, str) and len(trace) == 32 and _HEX.fullmatch(trace) and int(trace, 16) != 0
    valid_span = isinstance(span, str) and len(span) == 16 and _HEX.fullmatch(span) and int(span, 16) != 0
    if valid_trace and valid_span:
        return {"state": "valid", "traceId": trace.lower(), "spanId": span.lower()}
    if valid_trace and span is None:
        return {"state": "trace_only", "traceId": trace.lower()}
    if trace is None and valid_span:
        return {"state": "span_unresolved", "spanId": span.lower()}
    return {"state": "invalid"}


def _severity(record):
    number = record.get("severityNumber")
    if number is not None and (isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= 24):
        return None, "INVALID_SEVERITY"
    result = {"number": number or 0, "class": "unspecified"}
    if number:
        result["class"] = ("trace" if number <= 4 else "debug" if number <= 8 else "info" if number <= 12
                           else "warn" if number <= 16 else "error" if number <= 20 else "fatal")
    return result, None


def _record(raw, resource):
    if not isinstance(raw, dict):
        return None, "INVALID_LOG_RECORD"
    source_time, source_valid = _uint64(raw.get("timeUnixNano", 0))
    observed_time, observed_valid = _uint64(raw.get("observedTimeUnixNano", 0))
    if not source_valid or not observed_valid:
        return None, "INVALID_TIMESTAMP"
    severity, reason = _severity(raw)
    if reason:
        return None, reason
    result = {"resource": dict(resource), "context": _context(raw), "severity": severity}
    timestamp = source_time or observed_time
    if timestamp is not None:
        result["timestampUnixNano"] = timestamp
        result["timestampSource"] = "event" if source_time else "observed"
    return result, None


def _valid_collection_scope(scope):
    if scope is None:
        return None, None
    if (not isinstance(scope, dict) or not all(isinstance(scope.get(key), str) and IDENTIFIER.fullmatch(scope[key])
                                               for key in ("tenant", "source"))):
        return None, "INVALID_COLLECTION_SCOPE"
    return {"tenant": scope["tenant"], "source": scope["source"]}, None


def normalize_export(document, *, max_records=MAX_RECORDS, max_document_bytes=MAX_DOCUMENT_BYTES,
                     collection_scope=None):
    """Normalize an OTLP/HTTP JSON ExportLogsServiceRequest object.

    Unknown OTLP fields are ignored. This object helper receives an already-
    materialized object, so its document limit is checked after serialization;
    use ``read_export`` for a bounded file-read boundary. Malformed known
    shapes reject only their affected resource/scope/record and report generic
    reasons, never raw input.
    """
    if not isinstance(max_records, int) or not 1 <= max_records <= MAX_RECORDS:
        raise ValueError("Invalid record limit")
    if not isinstance(max_document_bytes, int) or max_document_bytes < 1:
        raise ValueError("Invalid document byte limit")
    collection_scope, scope_reason = _valid_collection_scope(collection_scope)
    if scope_reason:
        return {"status": "ERROR", "records": [], "reasons": [scope_reason]}
    try:
        encoded = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError):
        return {"status": "ERROR", "records": [], "reasons": ["INVALID_JSON_OBJECT"]}
    if len(encoded) > max_document_bytes:
        return {"status": "ERROR", "records": [], "reasons": ["DOCUMENT_BYTE_LIMIT"]}
    if not isinstance(document, dict) or not isinstance(document.get("resourceLogs"), list):
        return {"status": "ERROR", "records": [], "reasons": ["INVALID_RESOURCE_LOGS"]}
    records, reasons, capped = [], set(), False
    for resource_logs in document["resourceLogs"]:
        if not isinstance(resource_logs, dict):
            reasons.add("INVALID_RESOURCE_LOG")
            continue
        resource, reason = _resource(resource_logs.get("resource"))
        if reason:
            reasons.add(reason)
            continue
        scopes = resource_logs.get("scopeLogs")
        if not isinstance(scopes, list):
            reasons.add("INVALID_SCOPE_LOGS")
            continue
        for scope in scopes:
            if not isinstance(scope, dict) or not isinstance(scope.get("logRecords"), list):
                reasons.add("INVALID_SCOPE_LOG")
                continue
            for log_record in scope["logRecords"]:
                if len(records) >= max_records:
                    capped = True
                    continue
                normalized, reason = _record(log_record, resource)
                if reason:
                    reasons.add(reason)
                else:
                    if collection_scope is not None:
                        normalized["collectionScope"] = dict(collection_scope)
                    records.append(normalized)
    if capped:
        reasons.add("RECORD_LIMIT")
    return {"status": "PARTIAL" if reasons else "NORMALIZED", "records": records,
            "reasons": sorted(reasons), "budgets": {"documentBytes": max_document_bytes, "records": max_records},
            "policy": "body-free resource allowlist; arbitrary attributes and rejected raw records discarded"}


def normalize_bytes(payload, **kwargs):
    """Decode one bounded JSON byte payload before object normalization."""
    maximum = kwargs.get("max_document_bytes", MAX_DOCUMENT_BYTES)
    if not isinstance(maximum, int) or maximum < 1:
        raise ValueError("Invalid document byte limit")
    if not isinstance(payload, bytes) or len(payload) > maximum:
        return {"status": "ERROR", "records": [], "reasons": ["DOCUMENT_BYTE_LIMIT"]}
    try:
        return normalize_export(json.loads(payload.decode("utf-8")), **kwargs)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"status": "ERROR", "records": [], "reasons": ["INVALID_JSON"]}


def read_export(path, **kwargs):
    """Read at most the configured byte limit plus one byte before decoding."""
    maximum = kwargs.get("max_document_bytes", MAX_DOCUMENT_BYTES)
    if not isinstance(maximum, int) or maximum < 1:
        raise ValueError("Invalid document byte limit")
    try:
        with Path(path).open("rb") as export_file:
            return normalize_bytes(export_file.read(maximum + 1), **kwargs)
    except OSError:
        return {"status": "ERROR", "records": [], "reasons": ["INVALID_JSON"]}


def _selection(selection):
    if not isinstance(selection, dict):
        return None, "INVALID_CALLER_SCOPE"
    collection_scope, scope_reason = _valid_collection_scope(selection)
    if scope_reason:
        return None, "INVALID_CALLER_SCOPE"
    try:
        build = build_identity(selection.get("buildIdentity", {}))
    except (AttributeError, ValueError):
        return None, "INVALID_EXPECTED_BUILD_IDENTITY"
    config = selection.get("telemetryConfigSha256")
    if not isinstance(config, str) or not HEX64.fullmatch(config):
        return None, "INVALID_EXPECTED_TELEMETRY_CONFIG"
    trace, span = selection.get("traceId"), selection.get("spanId")
    if trace is not None:
        if not (isinstance(trace, str) and len(trace) == 32 and _HEX.fullmatch(trace) and int(trace, 16) != 0):
            return None, "INVALID_EXPECTED_TRACE_CONTEXT"
        trace = trace.lower()
    if span is not None:
        if trace is None or not (isinstance(span, str) and len(span) == 16 and _HEX.fullmatch(span) and int(span, 16) != 0):
            return None, "INVALID_EXPECTED_TRACE_CONTEXT"
        span = span.lower()
    return (build, config, trace, span, collection_scope), None


def correlate(records, selection):
    """Return only records matching an explicit build/config and optional context.

    This is a metadata filter, not authentication or proof of method execution,
    causation, tenancy authority, or current source selection.
    """
    expected, reason = _selection(selection)
    if reason:
        return {"status": "UNRESOLVED", "matches": [], "reasons": [reason]}
    if not isinstance(records, list):
        return {"status": "UNRESOLVED", "matches": [], "reasons": ["INVALID_NORMALIZED_RECORDS"]}
    build, config, trace, span, collection_scope = expected
    matches, reasons = [], set()
    for record in records:
        if not isinstance(record, dict):
            reasons.add("INVALID_NORMALIZED_RECORD")
            continue
        if record.get("collectionScope") is None:
            reasons.add("MISSING_COLLECTION_SCOPE")
            continue
        if record.get("collectionScope") != collection_scope:
            reasons.add("COLLECTION_SCOPE_MISMATCH")
            continue
        resource = record.get("resource", {})
        try:
            actual_build = build_identity(resource)
        except (AttributeError, ValueError):
            reasons.add("MISSING_OR_INVALID_BUILD_IDENTITY")
            continue
        if actual_build != build:
            reasons.add("BUILD_IDENTITY_MISMATCH")
            continue
        if resource.get("configSha256") != config:
            reasons.add("TELEMETRY_CONFIG_MISMATCH")
            continue
        context = record.get("context", {})
        if trace is not None and (context.get("state") not in {"valid", "trace_only"}
                                  or context.get("traceId") != trace):
            reasons.add("TRACE_CONTEXT_MISMATCH")
            continue
        if span is not None and (context.get("state") != "valid" or context.get("spanId") != span):
            reasons.add("TRACE_CONTEXT_MISMATCH")
            continue
        matches.append(record)
    return {"status": "MATCHED" if matches else "UNRESOLVED", "matches": matches,
            "reasons": sorted(reasons), "scope": collection_scope,
            "limitations": ["collection scope is external provenance, not authorization",
                            "no execution, causation, or source-latest inference"]}
