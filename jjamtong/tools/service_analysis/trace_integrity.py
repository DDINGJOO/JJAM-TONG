"""Read trace-selected integrity reports without raw capture access."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path

from jjamtong.tools.trace_integrity.compare import _descriptor, _scope_matches, _valid_text

MAX_REGISTRY_BYTES = 64 * 1024
MAX_REPORT_BYTES = 256 * 1024
MAX_REPORTS = 32
MAX_TOTAL_REPORT_BYTES = 8 * 1024 * 1024
MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 4096
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_TRACE = re.compile(r"[0-9a-f]{32}\Z")
_REPORT_VERSION = re.compile(r"trace-integrity-v[1-9][0-9]*\Z")
_RESULTS = frozenset(("MATCHED_INPUTS", "MISMATCH", "PARTIAL_INPUTS", "UNAVAILABLE_INPUTS", "INVALID_COMPARISON"))
_DESCRIPTOR_FAILURES = frozenset(("INVALID_DESCRIPTOR", "INVALID_DESCRIPTOR_FIELDS", "INVALID_SNAPSHOT",
    "INVALID_WINDOW", "INVALID_DESCRIPTOR_VALUE", "INVALID_WINDOW_INTERVAL"))
_REASONS = _DESCRIPTOR_FAILURES | frozenset(("INVALID_BUDGET",
    "PROVENANCE_SCOPE_MISMATCH", "GENERATION_NOT_DISTINCT", "SYMLINK_INPUT", "NONREGULAR_INPUT",
    "UNAVAILABLE_INPUT", "TIMEOUT", "FILE_BYTE_LIMIT", "LINE_BYTE_LIMIT", "PARTIAL_FINAL_LINE",
    "SPAN_LIMIT", "INVALID_RESOURCE_SPANS_JSON", "INVALID_RESOURCE_SPANS_SHAPE", "INVALID_SCOPE_SPANS",
    "INVALID_SPAN_ID", "UNCANONICAL_SPAN", "CONFLICTING_DUPLICATE", "EMPTY_INPUT", "NO_VALID_SPANS",
    "SELECTED_TRACE_MISSING_ORIGINAL", "SELECTED_TRACE_MISSING_CANDIDATE", "CHANGED_DURING_READ"))
_POLICY = {"mode": "READ_ONLY_COMPARISON", "automaticAdoption": False, "originalsPreserved": True,
           "historicalIntegrity": "UNVERIFIED", "sourceAuthentication": "NOT_INDEPENDENTLY_AUTHENTICATED"}
_LIMITATIONS = ["This comparison covers only the exact selected trace in the supplied inputs.",
                "Upstream capture completeness and source authentication are not independently verified.",
                "This read-only comparison does not repair database evidence or establish historical retention."]
_HISTORY_FIELDS = {"limit", "cursor", "report_id"}


class _UnsupportedReport(ValueError):
    pass


def _duplicates(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _constant(_value):
    raise ValueError("non-finite JSON number")


def _json(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_duplicates, parse_constant=_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
        raise ValueError("invalid JSON") from error
    nodes = 0
    def walk(item, depth=0):
        nonlocal nodes
        nodes += 1
        if nodes > MAX_JSON_NODES or depth > MAX_JSON_DEPTH:
            raise ValueError("JSON budget exceeded")
        if isinstance(item, dict):
            for child in item.values(): walk(child, depth + 1)
        elif isinstance(item, list):
            for child in item: walk(child, depth + 1)
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("non-finite JSON number")
    walk(value)
    return value


def _read_pinned(path, limit):
    """Read exactly one regular file, rejecting symlinks and concurrent replacement."""
    path = Path(path)
    try:
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("not a regular file")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError("not a regular file")
            if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
                raise ValueError("changed during read")
            raw = stream.read(limit + 1)
        after = os.lstat(path)
        if (not stat.S_ISREG(after.st_mode) or len(raw) > limit or (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) !=
                (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)):
            raise ValueError("changed during read")
        return raw
    except (OSError, ValueError) as error:
        raise ValueError("local report unavailable") from error


def _scope(value):
    try:
        parsed, error = _descriptor(value)
    except OverflowError as error:
        raise ValueError("invalid descriptor") from error
    if error:
        raise ValueError("invalid descriptor")
    return parsed


def _scope_key(scope):
    if not isinstance(scope, dict) or set(scope) != {"tenant", "sourceId", "snapshot"}:
        raise ValueError("Invalid trace history scope")
    if not _valid_text(scope["tenant"]) or not _valid_text(scope["sourceId"]):
        raise ValueError("Invalid trace history source")
    snapshot = scope["snapshot"]
    if (not isinstance(snapshot, dict) or set(snapshot) != {"runId", "indexSha256"}
            or not _valid_text(snapshot["runId"]) or not isinstance(snapshot["indexSha256"], str)
            or not _SHA256.fullmatch(snapshot["indexSha256"])):
        raise ValueError("Invalid trace history snapshot")
    return scope["tenant"], scope["sourceId"], snapshot["runId"], snapshot["indexSha256"]


def _nonnegative(value):
    return type(value) is int and value >= 0


def _positive_timeout(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and value > 0
    except OverflowError:
        return False


def _input(value):
    expected = {"observedBytes", "contentSha256", "contentComplete", "exactDuplicates", "conflictingDuplicates", "reasons"}
    if not isinstance(value, dict) or set(value) != expected or not _nonnegative(value["observedBytes"]):
        raise ValueError("invalid input")
    if not isinstance(value["contentSha256"], str) or not _SHA256.fullmatch(value["contentSha256"]):
        raise ValueError("invalid input")
    if type(value["contentComplete"]) is not bool or not _nonnegative(value["exactDuplicates"]) or not _nonnegative(value["conflictingDuplicates"]):
        raise ValueError("invalid input")
    if (not isinstance(value["reasons"], list) or not all(isinstance(item, str) for item in value["reasons"])
            or len(set(value["reasons"])) != len(value["reasons"]) or any(item not in _REASONS for item in value["reasons"])):
        raise ValueError("invalid input")
    return {key: value[key] for key in expected}


def _report(raw, expected_sha, *, diagnostic_scope=None):
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("report digest differs")
    value = _json(raw)
    if (not isinstance(value, dict) or not isinstance(value.get("version"), str)
            or not _REPORT_VERSION.fullmatch(value["version"])):
        raise ValueError("invalid report version")
    if value["version"] != "trace-integrity-v2":
        raise _UnsupportedReport("unsupported report")
    expected = {"version", "selection", "limits", "result", "reasons", "provenance", "inputs", "differences"}
    if set(value) not in (expected, expected | {"selectedSpanCounts"}):
        raise ValueError("invalid report")
    selection = value["selection"]
    if not isinstance(selection, dict) or set(selection) != {"kind", "traceId"} or selection.get("kind") != "TRACE_ID" or not isinstance(selection.get("traceId"), str) or not _TRACE.fullmatch(selection["traceId"]) or selection["traceId"] == "0" * 32:
        raise ValueError("invalid selection")
    limits = value["limits"]
    if (not isinstance(limits, dict) or set(limits) != {"maxBytes", "maxLineBytes", "maxSpans", "timeoutSeconds", "sampleLimit"}
            or not all(type(limits[key]) is int and limits[key] > 0 for key in ("maxBytes", "maxLineBytes", "maxSpans", "sampleLimit"))
            or not _positive_timeout(limits["timeoutSeconds"])):
        raise ValueError("invalid limits")
    result, reasons = value["result"], value["reasons"]
    if (not isinstance(result, str) or result not in _RESULTS or not isinstance(reasons, list)
            or not all(isinstance(item, str) for item in reasons) or len(set(reasons)) != len(reasons)
            or any(item not in _REASONS for item in reasons)):
        raise ValueError("invalid result")
    if "selectedSpanCounts" not in value:
        # The comparator stops before reading either input when it cannot validate
        # a descriptor. The operator's binding controls who can see this reason.
        if (diagnostic_scope is None or result != "INVALID_COMPARISON" or not reasons
                or not _DESCRIPTOR_FAILURES.issuperset(reasons)
                or any(value[key] != {} for key in ("provenance", "inputs", "differences"))):
            raise ValueError("invalid comparison diagnostic")
        _scope_key(diagnostic_scope)
        return {"comparisonVersion": value["version"], "result": result, "selection": selection,
                "reasons": reasons, "provenanceStatus": "UNVERIFIED", "scopeBinding": "OPERATOR_DECLARED"}
    counts = value["selectedSpanCounts"]
    if not isinstance(counts, dict) or set(counts) != {"original", "candidate"} or not all(_nonnegative(counts.get(key)) for key in counts):
        raise ValueError("invalid selected counts")
    provenance = value["provenance"]
    if not isinstance(provenance, dict) or set(provenance) != {"original", "candidate"}:
        raise ValueError("invalid provenance")
    original, candidate = _scope(provenance["original"]), _scope(provenance["candidate"])
    if not _scope_matches(original, candidate) or original["generation"] == candidate["generation"]:
        raise ValueError("invalid provenance")
    inputs = value["inputs"]
    if not isinstance(inputs, dict) or set(inputs) != {"original", "candidate"}:
        raise ValueError("invalid inputs")
    safe_inputs = {key: _input(inputs[key]) for key in ("original", "candidate")}
    if any(item["observedBytes"] > limits["maxBytes"] for item in safe_inputs.values()):
        raise ValueError("input exceeds report budget")
    if any(counts[key] > limits["maxSpans"] for key in counts):
        raise ValueError("selected counts exceed report budget")
    differences = value["differences"]
    count_keys = {"missing", "added", "changed", "duplicateCountChanged"}
    if (not isinstance(differences, dict) or set(differences) != count_keys | {"counts"}
            or not isinstance(differences["counts"], dict) or set(differences["counts"]) != count_keys
            or not all(_nonnegative(differences["counts"][key]) for key in count_keys)
            or any(not isinstance(differences[key], list) or len(differences[key]) > limits["sampleLimit"] for key in count_keys)):
        raise ValueError("invalid differences")
    for key in count_keys:
        if any(not isinstance(item, dict) or set(item) != {"traceId", "spanId"} or item.get("traceId") != selection["traceId"] or not isinstance(item.get("spanId"), str) or not re.fullmatch(r"[0-9a-f]{16}", item["spanId"]) for item in differences[key]):
            raise ValueError("invalid differences")
        if differences["counts"][key] < len(differences[key]):
            raise ValueError("inconsistent differences")
    difference_counts = differences["counts"]
    shared_original = counts["original"] - difference_counts["missing"]
    shared_candidate = counts["candidate"] - difference_counts["added"]
    if (difference_counts["missing"] > counts["original"]
            or difference_counts["added"] > counts["candidate"]
            or shared_original != shared_candidate
            or difference_counts["changed"] > shared_original
            or difference_counts["duplicateCountChanged"] > shared_original):
        raise ValueError("inconsistent selected differences")
    zero = all(differences["counts"][key] == 0 for key in count_keys)
    complete = all(item["contentComplete"] and item["observedBytes"] > 0 and not item["reasons"] and not item["conflictingDuplicates"] for item in safe_inputs.values())
    if result == "MATCHED_INPUTS" and (not complete or not zero or not all(counts.values()) or reasons):
        raise ValueError("success consistency failure")
    if result == "MISMATCH" and (not complete or zero or not all(counts.values()) or reasons):
        raise ValueError("mismatch consistency failure")
    if result in ("PARTIAL_INPUTS", "UNAVAILABLE_INPUTS") and not reasons:
        raise ValueError("partial consistency failure")
    if result == "INVALID_COMPARISON" and not reasons:
        raise ValueError("invalid consistency failure")
    return {"comparisonVersion": value["version"], "result": result, "selection": selection,
            "provenance": {"original": original, "candidate": candidate},
            "inputs": {side: {key: item[key] for key in ("observedBytes", "contentSha256", "contentComplete")}
                       for side, item in safe_inputs.items()},
            "counts": differences["counts"], "selectedSpanCounts": counts, "reasons": reasons}


def _matches_report(report, trace_id, scope, *, diagnostic_scope=None):
    if report["selection"]["traceId"] != trace_id:
        return False
    if "provenanceStatus" in report:
        return diagnostic_scope is not None and diagnostic_scope == scope
    return all(all(provenance[key] == scope[key] for key in scope)
               for provenance in report["provenance"].values())


def _comparison_page(matches, cursor=None, *, unsupported=False):
    reports, diagnostics = [], []
    for match in matches:
        (diagnostics if "provenanceStatus" in match else reports).append(match)
    status = "AVAILABLE" if reports else "UNAVAILABLE" if diagnostics else "NOT_FOUND"
    page = {"status": status, "reports": reports, "nextCursor": cursor}
    if diagnostics:
        page["comparisonDiagnostics"] = diagnostics
    if unsupported:
        page["reasonCodes"] = ["UNSUPPORTED_REPORT_VERSION"]
        if status == "NOT_FOUND":
            page["status"] = "UNSUPPORTED"
    return page


def _history_limit(limit):
    if type(limit) is not int or not 1 <= limit <= MAX_REPORTS:
        raise ValueError("Invalid trace history page limit")
    return limit


class TraceIntegrityWorkspace:
    """A safe projection over immutable report bytes and verified runtime scope."""
    def __init__(self, workspace, config_path=None, *, history=None):
        if config_path is not None and history is not None:
            raise ValueError("Choose one trace integrity report source")
        self.workspace = workspace
        self._history = None if history is None else dict(history)
        self._status, self._reports, self._has_unsupported_reports = self._load(config_path)

    def __getattr__(self, name):
        return getattr(self.workspace, name)

    @staticmethod
    def _load(config_path):
        if config_path is None:
            return "NOT_CONFIGURED", (), False
        try:
            path = Path(config_path)
            raw = _read_pinned(path, MAX_REGISTRY_BYTES)
            config = _json(raw)
            if not isinstance(config, dict) or set(config) != {"schema", "reports"} or config.get("schema") != "jjamtong.trace-integrity-registry.v1" or not isinstance(config["reports"], list) or not config["reports"] or len(config["reports"]) > MAX_REPORTS:
                raise ValueError("invalid registry")
            entries, total, ids, unsupported = [], 0, set(), False
            for item in config["reports"]:
                fields = {"id", "path", "sha256"}
                if (not isinstance(item, dict) or set(item) not in (fields, fields | {"diagnosticScope"})
                        or not isinstance(item["id"], str) or not _ID.fullmatch(item["id"]) or item["id"] in ids
                        or not isinstance(item["path"], str) or not item["path"]
                        or not isinstance(item["sha256"], str) or not _SHA256.fullmatch(item["sha256"])):
                    raise ValueError("invalid registry")
                ids.add(item["id"])
                report_path = Path(item["path"])
                if not report_path.is_absolute(): report_path = path.parent / report_path
                report_raw = _read_pinned(report_path, MAX_REPORT_BYTES)
                total += len(report_raw)
                if total > MAX_TOTAL_REPORT_BYTES: raise ValueError("report budget exceeded")
                diagnostic_scope = item.get("diagnosticScope")
                if "diagnosticScope" in item:
                    _scope_key(diagnostic_scope)
                try:
                    parsed = _report(report_raw, item["sha256"], diagnostic_scope=diagnostic_scope)
                except _UnsupportedReport:
                    unsupported = True
                    continue
                if "diagnosticScope" in item and "provenanceStatus" not in parsed:
                    raise ValueError("invalid diagnostic binding")
                entries.append({"id": item["id"], "sha256": item["sha256"], "report": parsed,
                                "diagnosticScope": diagnostic_scope})
            return "AVAILABLE", tuple(entries), unsupported
        except (TypeError, ValueError):
            return "UNAVAILABLE", (), False

    def trace_integrity(self, params):
        if not isinstance(params, dict): raise ValueError("Invalid query")
        allowed = {"endpoint_id", "method_id", "trace_id", "version", "match", "workspace_generation"}
        if self._history is not None:
            allowed |= _HISTORY_FIELDS
        if set(params) - allowed or not isinstance(params.get("trace_id"), str) or not _TRACE.fullmatch(params["trace_id"]) or params["trace_id"] == "0" * 32:
            raise ValueError("Unsupported query field")
        options = {}
        if "report_id" in params:
            report_id = params["report_id"]
            if not isinstance(report_id, str) or not _ID.fullmatch(report_id) or {"limit", "cursor"} & params.keys():
                raise ValueError("Invalid trace history detail query")
            options["report_id"] = report_id
        if "limit" in params:
            limit = params["limit"]
            if isinstance(limit, str) and re.fullmatch(r"[1-9][0-9]?", limit):
                limit = int(limit)
            options["limit"] = _history_limit(limit)
        if "cursor" in params:
            cursor = params["cursor"]
            if not isinstance(cursor, str) or not cursor or len(cursor) > 256:
                raise ValueError("Invalid trace history cursor")
            options["cursor"] = cursor
        runtime_params = {key: value for key, value in params.items() if key not in _HISTORY_FIELDS}
        runtime = self.workspace.runtime_trace_bounded(runtime_params, max_spans=1)
        trace_id = params["trace_id"]
        base = {"schema": "jjamtong.trace-integrity-query.v1", "status": "UNRESOLVED", "selectedTraceId": trace_id,
                "reports": [], "policy": dict(_POLICY), "limitations": list(_LIMITATIONS)}
        scope = runtime.get("runtimeScope")
        ref = runtime.get("ref")
        if (runtime.get("availability") != "LINKED" or not isinstance(scope, dict)
                or set(scope) != {"tenant", "sourceId"} or not isinstance(ref, dict)
                or set(ref) != {"runId", "indexSha256"} or "trace" not in runtime):
            return base
        base["scope"] = {"tenant": scope["tenant"], "sourceId": scope["sourceId"], "snapshot": dict(ref)}
        if self._history is not None:
            history = self._history.get((scope["tenant"], scope["sourceId"]))
            if history is None:
                base["status"] = "NOT_CONFIGURED"
            else:
                result = history.query(trace_id, base["scope"], **options)
                base.update(status=result["status"], reports=result["reports"], nextCursor=result["nextCursor"])
                for field in ("comparisonDiagnostics", "reasonCodes"):
                    if field in result:
                        base[field] = result[field]
            return base
        if self._status != "AVAILABLE":
            base["status"] = self._status
            return base
        matches = []
        for item in self._reports:
            report = item["report"]
            if _matches_report(report, trace_id, base["scope"], diagnostic_scope=item["diagnosticScope"]):
                matches.append({"id": item["id"], "sha256": item["sha256"], **report})
        # A file with an unknown version has no verified Trace binding. Report
        # the registry limitation alongside scoped results or in an unsupported-only registry.
        unsupported = self._has_unsupported_reports and (bool(matches) or not self._reports)
        page = _comparison_page(matches, unsupported=unsupported)
        del page["nextCursor"]
        base.update(page)
        return base
