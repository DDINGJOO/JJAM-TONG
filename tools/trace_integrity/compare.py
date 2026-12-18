"""Read-only integrity comparison for explicitly selected OTLP JSONL captures.

This module deliberately has no database, collector, or ingest dependency.  A
result is evidence about only the two supplied files, not capture completeness.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = "trace-integrity-v1"
VERSION_V2 = "trace-integrity-v2"
DEFAULT_MAX_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_LINE_BYTES = 1024 * 1024
DEFAULT_MAX_SPANS = 50_000
DEFAULT_TIMEOUT_SECONDS = 10
SAMPLE_LIMIT = 20
_SAFE_TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/+\-]{0,127}\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_TRACE_ID = re.compile(r"[0-9a-f]{32}\Z")
_SPAN_ID = re.compile(r"[0-9a-f]{16}\Z")
_RFC3339 = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z")


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _valid_text(value):
    return isinstance(value, str) and bool(_SAFE_TEXT.fullmatch(value))


def _utc_timestamp(value):
    """Return a bounded, absolute RFC3339 instant normalized to UTC."""
    if not isinstance(value, str) or len(value) > 40 or not _RFC3339.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _descriptor(descriptor):
    """Return a safe, exact scope or a stable invalid reason.

    `authority` is an operator declaration (not authentication): requiring it
    prevents unknown provenance from becoming a successful comparison.
    """
    if not isinstance(descriptor, dict):
        return None, "INVALID_DESCRIPTOR"
    expected = {"tenant", "sourceId", "snapshot", "generation", "window", "authority"}
    if set(descriptor) != expected:
        return None, "INVALID_DESCRIPTOR_FIELDS"
    snapshot, window = descriptor.get("snapshot"), descriptor.get("window")
    if not isinstance(snapshot, dict) or set(snapshot) != {"runId", "indexSha256"}:
        return None, "INVALID_SNAPSHOT"
    if not isinstance(window, dict) or set(window) != {"from", "to"}:
        return None, "INVALID_WINDOW"
    index_sha256 = snapshot.get("indexSha256")
    window_from, window_to = _utc_timestamp(window.get("from")), _utc_timestamp(window.get("to"))
    if (not all(_valid_text(descriptor.get(key)) for key in ("tenant", "sourceId", "generation", "authority"))
            or not _valid_text(snapshot.get("runId")) or not isinstance(index_sha256, str)
            or not _HEX.fullmatch(index_sha256) or window_from is None or window_to is None):
        return None, "INVALID_DESCRIPTOR_VALUE"
    if window_from >= window_to:
        return None, "INVALID_WINDOW_INTERVAL"
    return {"tenant": descriptor["tenant"], "sourceId": descriptor["sourceId"],
            "snapshot": {"runId": snapshot["runId"], "indexSha256": index_sha256},
            "generation": descriptor["generation"],
            "window": {"from": window_from, "to": window_to},
            "authority": descriptor["authority"]}, None


def _scope_matches(left, right):
    return all(left[key] == right[key] for key in ("tenant", "sourceId", "snapshot", "window"))


def _safe_limits(max_bytes, max_line_bytes, max_spans, timeout_seconds):
    """Keep reports strict JSON even when callers supply NaN or arbitrary objects."""
    def safe_integer(value):
        return value if type(value) is int else None

    def safe_timeout(value):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return value
        return None

    return {"maxBytes": safe_integer(max_bytes), "maxLineBytes": safe_integer(max_line_bytes),
            "maxSpans": safe_integer(max_spans), "timeoutSeconds": safe_timeout(timeout_seconds),
            "sampleLimit": SAMPLE_LIMIT}


def _limits(max_bytes, max_line_bytes, max_spans, timeout_seconds):
    values = (max_bytes, max_line_bytes, max_spans)
    if any(type(value) is not int or value < 1 for value in values):
        return "INVALID_BUDGET"
    if (not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool)
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        return "INVALID_BUDGET"
    return None


def _empty_input():
    return {"observedBytes": 0, "contentSha256": hashlib.sha256(b"").hexdigest(),
            "contentComplete": False, "spans": {}, "exactDuplicates": 0,
            "conflictingDuplicates": 0, "reasons": []}


def _read_capture(path_value, max_bytes, max_line_bytes, max_spans, deadline):
    result = _empty_input()
    try:
        path = Path(path_value)
        initial = os.lstat(path)
        if stat.S_ISLNK(initial.st_mode):
            result["reasons"].append("SYMLINK_INPUT")
            return result
        if not stat.S_ISREG(initial.st_mode):
            result["reasons"].append("NONREGULAR_INPUT")
            return result
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except (OSError, TypeError, ValueError):
        result["reasons"].append("UNAVAILABLE_INPUT")
        return result
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "rb", closefd=True) as stream:
            before = os.fstat(stream.fileno())
            while True:
                if time.monotonic() > deadline:
                    result["reasons"].append("TIMEOUT")
                    break
                remaining = max_bytes - result["observedBytes"]
                if remaining <= 0:
                    break
                raw = stream.readline(min(max_line_bytes + 1, remaining + 1))
                if not raw:
                    result["contentComplete"] = True
                    break
                if len(raw) > remaining:
                    digest.update(raw[:remaining])
                    result["observedBytes"] += remaining
                    result["reasons"].append("FILE_BYTE_LIMIT")
                    break
                digest.update(raw)
                result["observedBytes"] += len(raw)
                if len(raw) > max_line_bytes:
                    result["reasons"].append("LINE_BYTE_LIMIT")
                    break
                if not raw.endswith(b"\n"):
                    result["reasons"].append("PARTIAL_FINAL_LINE")
                    break
                _add_line(result, raw, max_spans)
                if "SPAN_LIMIT" in result["reasons"]:
                    break
                if result["observedBytes"] >= max_bytes:
                    if before.st_size > result["observedBytes"]:
                        result["reasons"].append("FILE_BYTE_LIMIT")
                    else:
                        result["contentComplete"] = True
                    break
            after = os.fstat(stream.fileno())
        try:
            final = os.lstat(path)
        except OSError:
            final = None
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                initial.st_dev, initial.st_ino, initial.st_size, initial.st_mtime_ns) or final is None or (
                final.st_dev, final.st_ino, final.st_size, final.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            result["reasons"].append("CHANGED_DURING_READ")
            result["contentComplete"] = False
    except OSError:
        result["reasons"].append("UNAVAILABLE_INPUT")
        result["contentComplete"] = False
    result["contentSha256"] = digest.hexdigest()
    result["reasons"] = sorted(set(result["reasons"]))
    return result


def _add_line(result, raw, max_spans):
    try:
        text = raw.decode("utf-8")
        start = text.index("{")
        message = json.loads(text[start:], parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
                             object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        result["reasons"].append("INVALID_RESOURCE_SPANS_JSON")
        return
    if not isinstance(message, dict) or set(message) - {"resource", "scopeSpans", "schemaUrl"}:
        result["reasons"].append("INVALID_RESOURCE_SPANS_SHAPE")
        return
    resource, scopes = message.get("resource"), message.get("scopeSpans")
    if not isinstance(resource, dict) or not isinstance(scopes, list):
        result["reasons"].append("INVALID_RESOURCE_SPANS_SHAPE")
        return
    for scope in scopes:
        if not isinstance(scope, dict) or not isinstance(scope.get("spans"), list):
            result["reasons"].append("INVALID_SCOPE_SPANS")
            continue
        context = {key: value for key, value in scope.items() if key != "spans"}
        for span in scope["spans"]:
            processed = result.setdefault("_processedSpans", 0)
            if processed >= max_spans:
                result["reasons"].append("SPAN_LIMIT")
                return
            result["_processedSpans"] = processed + 1
            trace_id = span.get("traceId") if isinstance(span, dict) else None
            span_id = span.get("spanId") if isinstance(span, dict) else None
            if (not isinstance(span, dict) or not isinstance(trace_id, str) or not isinstance(span_id, str)
                    or not _TRACE_ID.fullmatch(trace_id) or not _SPAN_ID.fullmatch(span_id)):
                result["reasons"].append("INVALID_SPAN_ID")
                continue
            identity = (trace_id, span_id)
            try:
                content = hashlib.sha256(_canonical({"resource": resource, "resourceSchemaUrl": message.get("schemaUrl"),
                                                     "scope": context, "span": span})).hexdigest()
            except (TypeError, ValueError):
                result["reasons"].append("UNCANONICAL_SPAN")
                continue
            old = result["spans"].get(identity)
            if old is None:
                result["spans"][identity] = {"digest": content, "count": 1}
            elif old["digest"] == content:
                old["count"] += 1
                result["exactDuplicates"] += 1
            else:
                result["conflictingDuplicates"] += 1
                result["reasons"].append("CONFLICTING_DUPLICATE")


def _samples(items):
    return [{"traceId": key[0], "spanId": key[1]} for key in sorted(items)[:SAMPLE_LIMIT]]


def _trace_selection(trace_id):
    """Return an exact, supported v2 selection or its safe failure reason."""
    if not isinstance(trace_id, str) or not _TRACE_ID.fullmatch(trace_id):
        return None, "INVALID_TRACE_ID"
    if trace_id == "0" * 32:
        return None, "ZERO_TRACE_ID"
    return {"kind": "TRACE_ID", "traceId": trace_id}, None


def _report_template(trace_id):
    if trace_id is None:
        return {"version": VERSION, "limits": {}, "result": "INVALID_COMPARISON",
                "reasons": [], "provenance": {}, "inputs": {}, "differences": {}}
    return {"version": VERSION_V2, "limits": {}, "result": "INVALID_COMPARISON",
            "reasons": [], "provenance": {}, "inputs": {}, "differences": {}}


def _differences(original, candidate):
    old_keys, new_keys = set(original["spans"]), set(candidate["spans"])
    changed = {key for key in old_keys & new_keys if original["spans"][key]["digest"] != candidate["spans"][key]["digest"]}
    duplicate_count_changed = {key for key in old_keys & new_keys if original["spans"][key]["count"] != candidate["spans"][key]["count"]}
    return {"missing": _samples(old_keys - new_keys), "added": _samples(new_keys - old_keys),
            "changed": _samples(changed), "duplicateCountChanged": _samples(duplicate_count_changed),
            "counts": {"missing": len(old_keys - new_keys), "added": len(new_keys - old_keys),
                       "changed": len(changed), "duplicateCountChanged": len(duplicate_count_changed)}}


def _unique_object(pairs):
    """Reject duplicate JSON keys at every nested object level."""
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def compare(original_path, candidate_path, original_descriptor, candidate_descriptor, *,
            max_bytes=DEFAULT_MAX_BYTES, max_line_bytes=DEFAULT_MAX_LINE_BYTES,
            max_spans=DEFAULT_MAX_SPANS, timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
            trace_id=None):
    """Compare two explicit files without altering either input or any database."""
    limits = _safe_limits(max_bytes, max_line_bytes, max_spans, timeout_seconds)
    report = _report_template(trace_id)
    report["limits"] = limits
    limit_error = _limits(max_bytes, max_line_bytes, max_spans, timeout_seconds)
    if limit_error:
        report["reasons"] = [limit_error]
        return report
    selection = None
    if trace_id is not None:
        selection, selection_error = _trace_selection(trace_id)
        if selection_error:
            report["reasons"] = [selection_error]
            return report
        report["selection"] = selection
    original_scope, original_error = _descriptor(original_descriptor)
    candidate_scope, candidate_error = _descriptor(candidate_descriptor)
    if original_error or candidate_error:
        report["reasons"] = sorted(set(reason for reason in (original_error, candidate_error) if reason))
        return report
    report["provenance"] = {"original": original_scope, "candidate": candidate_scope}
    if not _scope_matches(original_scope, candidate_scope):
        report["reasons"] = ["PROVENANCE_SCOPE_MISMATCH"]
        return report
    if original_scope["generation"] == candidate_scope["generation"]:
        report["reasons"] = ["GENERATION_NOT_DISTINCT"]
        return report
    deadline = time.monotonic() + timeout_seconds
    original = _read_capture(original_path, max_bytes, max_line_bytes, max_spans, deadline)
    candidate = _read_capture(candidate_path, max_bytes, max_line_bytes, max_spans, deadline)
    report["inputs"] = {"original": {key: original[key] for key in ("observedBytes", "contentSha256", "contentComplete", "exactDuplicates", "conflictingDuplicates", "reasons")},
                        "candidate": {key: candidate[key] for key in ("observedBytes", "contentSha256", "contentComplete", "exactDuplicates", "conflictingDuplicates", "reasons")}}
    old_keys, new_keys = set(original["spans"]), set(candidate["spans"])
    if selection is not None:
        selected_trace = selection["traceId"]
        original = {**original, "spans": {key: value for key, value in original["spans"].items() if key[0] == selected_trace}}
        candidate = {**candidate, "spans": {key: value for key, value in candidate["spans"].items() if key[0] == selected_trace}}
        old_keys, new_keys = set(original["spans"]), set(candidate["spans"])
        report["selectedSpanCounts"] = {"original": len(old_keys), "candidate": len(new_keys)}
    report["differences"] = _differences(original, candidate)
    bad = set(original["reasons"]) | set(candidate["reasons"])
    if original["observedBytes"] == 0 or candidate["observedBytes"] == 0:
        bad.add("EMPTY_INPUT")
    if selection is None:
        if not old_keys or not new_keys:
            bad.add("NO_VALID_SPANS")
    else:
        if not old_keys:
            bad.add("SELECTED_TRACE_MISSING_ORIGINAL")
        if not new_keys:
            bad.add("SELECTED_TRACE_MISSING_CANDIDATE")
    if not original["contentComplete"] or not candidate["contentComplete"] or bad:
        report["result"] = "UNAVAILABLE_INPUTS" if "UNAVAILABLE_INPUT" in bad or "SYMLINK_INPUT" in bad or "NONREGULAR_INPUT" in bad else "PARTIAL_INPUTS"
        report["reasons"] = sorted(bad)
    elif report["differences"]["counts"] != {"missing": 0, "added": 0, "changed": 0, "duplicateCountChanged": 0}:
        report["result"] = "MISMATCH"
    else:
        report["result"] = "MATCHED_INPUTS"
    return report
