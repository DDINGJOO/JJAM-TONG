"""한 요청에서 관측한 직계 하위 구간의 시간을 집계한다."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
import re
import sys
from typing import Any, BinaryIO, Iterator, NoReturn, Protocol, Sequence, TypeVar, Union, cast

from ..method_evidence.evidence import (
    HEX64, IDENTIFIER, MAX_BYTES, TRACE_RECORD_LIMIT, build_identity, valid_id,
)

__all__ = ["child_span_coverage"]

_Item = TypeVar("_Item", covariant=True)
_Self = TypeVar("_Self")


class _ListInput(Protocol[_Item]):
    # Approximate a list statically while keeping the item type covariant.
    @property
    def __class__(self) -> type[list[Any]]: ...

    # Keep the setter compatible with object's __class__ descriptor.
    @__class__.setter
    def __class__(self, value: type[_Self], /) -> None: ...

    def __iter__(self) -> Iterator[_Item]: ...
    def copy(self) -> list[Any]: ...


_Interval = Union[_ListInput[int], tuple[int, int]]


def _snapshot(value: object, label: str, form: str) -> list[object]:
    if not issubclass(type(value), (list, tuple)):
        raise TypeError(f"{label} must be {form}")

    container = cast(Sequence[object], value)
    items: list[object] = []
    try:
        reported_length = len(container)
        # Normal exhaustion ends the loop after an iterator has been created.
        for item in container:
            items.append(item)
            if len(items) > reported_length:
                break
    except MemoryError:
        raise
    except Exception as error:
        raise TypeError(f"{label} must provide a valid length and iteration") from error
    if len(items) != reported_length:
        raise TypeError(f"{label} length must match the number of items yielded")
    return items


def _interval(bounds: object, label: str) -> tuple[int, int]:
    form = "a (start_ns, end_ns) list or tuple"
    pair = _snapshot(bounds, label, form)
    if len(pair) != 2:
        raise TypeError(f"{label} must be {form}")
    start, end = pair
    if type(start) is not int or type(end) is not int:
        raise TypeError(f"{label} bounds must be integers in nanoseconds")
    if start > end:
        raise ValueError(f"{label} start must be at or before its end")
    return start, end


def child_span_coverage(
    request: _Interval,
    child_spans: Union[_ListInput[_Interval], tuple[_Interval, ...]],
) -> dict[str, int]:
    """요청 안에서 하나 이상 관측한 시간, 중첩 시간, 미관측 시간을 반환한다.

    요청과 각 하위 구간은 같은 시간 기준의 정수 나노초 두 개를 담은 리스트
    또는 튜플이다. ``[start, end)``는 시작을 포함하고 끝을 제외한다. 경계 값은
    파이썬의 기본 정수형 ``int``여야 한다. 하위 구간 목록도 리스트 또는 튜플로
    전달한다. 하위 구간의 순서는 자유롭고 각 구간은 요청 범위에 포함되어야 한다.
    길이가 0인 구간은 허용하며 시간 합계에 기여하지 않는다. 잘못된 형식은
    ``TypeError``, 역전되거나 요청 범위를 벗어난 구간은 ``ValueError``를 낸다.

    리스트의 타입 힌트는 원소 타입과 컨테이너의 구조를 검사한다. 실행 중에는
    요청, 각 하위 구간, 하위 구간 목록에 실제 리스트, 튜플과 그 하위 클래스를
    허용한다. 각 컨테이너에서 한 번 반복해 얻은 항목으로 길이와 값을 확인한다.
    ``len()``이 보고한 길이와 항목 수가 다르면 해당 입력 위치의 ``TypeError``를
    낸다. 길이 조회, 반복자 생성, 항목 읽기에서 입력 처리 오류가 발생하면
    입력 위치를 담은 ``TypeError``를 내고 원래 예외를 원인으로 보존한다.

    호출자는 출처와 접근 권한을 확인하고 같은 요청과 버전에 속하는 직계 하위
    구간을 전달한다. ``observed_ns``는 하위 구간의 합집합 길이다. 그중 두 개 이상이
    겹친 시간을 ``overlap_ns``로 반환하며, 세 개 이상이 겹쳐도 한 번만 센다.
    ``unobserved_ns``는 제공된 구간이 덮지 않는 시간이다. 처리 지연과 수집
    완전성은 별도의 근거로 판단한다. 빈 목록은 관측한 하위 구간이 없다는 입력이다.
    하위 구간 자료가 누락되었거나 수집 여부를 모를 때는 호출자가 그 상태를 보존한다.

    >>> child_span_coverage((0, 120), [(40, 100), (10, 60)])
    {'observed_ns': 90, 'overlap_ns': 20, 'unobserved_ns': 30}
    """
    request_start, request_end = _interval(request, "request")
    children = _snapshot(child_spans, "child_spans", "a list or tuple of intervals")

    changes: dict[int, int] = {}
    for index, bounds in enumerate(children):
        label = f"child_spans[{index}]"
        start, end = _interval(bounds, label)
        if start < request_start or end > request_end:
            raise ValueError(f"{label} must be within the request interval")
        changes[start] = changes.get(start, 0) + 1
        changes[end] = changes.get(end, 0) - 1

    observed = overlap = active = 0
    previous = request_start
    for timestamp, change in sorted(changes.items()):
        elapsed = timestamp - previous
        if active >= 1:
            observed += elapsed
        if active >= 2:
            overlap += elapsed
        active += change
        previous = timestamp

    return {
        "observed_ns": observed,
        "overlap_ns": overlap,
        "unobserved_ns": request_end - request_start - observed,
    }


_SCOPE_FIELDS = ("analysisRunId", "indexSha256", "analysisConfigSha256", "traceId", "buildIdentity")
_RECORD_FIELDS = ("spans", "edges", "rejected")
_SPAN_SCOPE_ERROR = "SPAN_SCOPE_MISSING_OR_INVALID"
_APPROVAL_LIMIT = 64 * 1024
_DECIMAL_NS = re.compile(r"[0-9]{1,20}")
_OVERSIZED_INTEGER = object()
_COLLECTION_LIMITS = {"OUTPUT_BYTE_LIMIT", "PER_TRACE_RECORD_LIMIT"}
_REJECTION_REASONS = {"MISSING_BUILD_IDENTITY", "BUILD_IDENTITY_MISMATCH", "TELEMETRY_CONFIG_MISMATCH"}
_COLLECTION_REASONS = _COLLECTION_LIMITS | _REJECTION_REASONS | {
    "NO_MATCHING_SPANS", "PARENT_EXTERNAL_OR_NOT_COLLECTED", "INVALID_SPAN_ID",
    "DUPLICATE_RESOURCE_ATTRIBUTE", "DUPLICATE_SPAN_ATTRIBUTE",
}


class _Refusal(Exception):
    def __init__(self, status: str, *reasons: str):
        self.result = {"status": status, "reasons": sorted(set(reasons))}


def _unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def _invalid_constant(_):
    raise ValueError("invalid JSON constant")


def _json_integer(token):
    # Preserve valid JSON and let field validators reject the value without converting it.
    max_length = 21 if token.startswith("-") else 20
    if len(token) > max_length:
        return _OVERSIZED_INTEGER
    return int(token)


def _decode(data: bytes | bytearray, reason: str):
    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant, parse_int=_json_integer,
        )
    except (ValueError, RecursionError):
        raise _Refusal("UNKNOWN", reason) from None


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _build(value, reason):
    if isinstance(value, dict):
        try:
            return build_identity(value)
        except ValueError:
            pass
    raise _Refusal("UNKNOWN", reason)


def _scope(record, reason):
    if (not _matches(IDENTIFIER, record.get("analysisRunId"))
            or not _matches(HEX64, record.get("indexSha256"))
            or not _matches(HEX64, record.get("analysisConfigSha256"))
            or not valid_id(record.get("traceId"), 32)):
        raise _Refusal("UNKNOWN", reason)
    return dict(
        {key: record[key] for key in _SCOPE_FIELDS[:-1]},
        buildIdentity=_build(record.get("buildIdentity"), reason),
    )


def _authorize(value, span_id):
    reason = "APPROVAL_MISSING_OR_INVALID"
    if value is None:
        raise _Refusal("UNKNOWN", reason)
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        raise _Refusal("UNKNOWN", reason) from None
    if len(encoded) > _APPROVAL_LIMIT:
        raise _Refusal("PARTIAL", "APPROVAL_LIMIT")
    approval = _decode(encoded, reason)
    if not isinstance(approval, dict) or type(approval.get("read")) is not bool:
        raise _Refusal("UNKNOWN", reason)
    if not approval["read"]:
        raise _Refusal("DENIED", "READ_NOT_APPROVED")
    if (not all(_matches(HEX64, approval.get(key)) for key in ("traceSha256", "telemetryConfigSha256"))
            or not valid_id(approval.get("spanId"), 16) or not valid_id(span_id, 16)):
        raise _Refusal("UNKNOWN", reason)
    scope = _scope(approval, reason)
    if approval["spanId"] != span_id:
        raise _Refusal("MISMATCH", "SPAN_SELECTION_MISMATCH")
    return dict(scope, telemetryConfigSha256=approval["telemetryConfigSha256"],
                traceSha256=approval["traceSha256"])


def _span_matches_scope(row: dict[str, Any], scope: dict[str, Any]) -> bool | None:
    """Return false for a confirmed mismatch and None for incomplete scope evidence."""
    trace_id = row.get("traceId")
    trace_valid = valid_id(trace_id, 32)
    if trace_valid and trace_id != scope["traceId"]:
        return False

    resource = row.get("resource")
    if not isinstance(resource, dict):
        return None
    config = resource.get("configSha256")
    config_valid = _matches(HEX64, config)
    if config_valid and config != scope["telemetryConfigSha256"]:
        return False

    try:
        identity = build_identity(resource)
    except ValueError:
        return None
    if identity != scope["buildIdentity"]:
        return False
    return True if trace_valid and config_valid else None


def _span_index(rows, scope, reasons, limits):
    spans = {}
    errors = set()
    for row in rows:
        if not isinstance(row, dict):
            errors.add("SPAN_IDENTITY_MISSING_OR_INVALID")
            continue
        matches = _span_matches_scope(row, scope)
        if matches is False:
            raise _Refusal("MISMATCH", "SPAN_SCOPE_MISMATCH", *limits)
        if not valid_id(row.get("spanId"), 16):
            errors.add("SPAN_IDENTITY_MISSING_OR_INVALID")
            continue
        span_id = row["spanId"]
        if span_id in spans:
            errors.add("DUPLICATE_SPAN_ID")
        spans[span_id] = row
        if matches is None:
            errors.add(_SPAN_SCOPE_ERROR)
    if errors:
        raise _Refusal("UNKNOWN", *errors, *reasons)
    return spans


def _checked_parents(spans, edges, collection_reasons, *, spans_truncated, edges_truncated):
    reason = "PARENT_RELATION_MISSING_OR_INVALID"
    parents = {}
    for span_id, row in spans.items():
        parent = row.get("parentSpanId")
        if "parentSpanId" not in row or (parent is not None and not valid_id(parent, 16)):
            raise _Refusal("UNKNOWN", reason, *collection_reasons)
        if parent is not None:
            parents[span_id] = parent
    edge_parents = {}
    for edge in edges:
        if not isinstance(edge, dict) or not valid_id(edge.get("childSpanId"), 16):
            raise _Refusal("UNKNOWN", reason, *collection_reasons)
        child = edge["childSpanId"]
        parent = edge.get("parentSpanId")
        state = edge.get("parentState")
        if (not valid_id(parent, 16) or child in edge_parents
                or state not in ("collected", "external-or-not-collected")
                or edge.get("relation") != "observed-span-parent"):
            raise _Refusal("UNKNOWN", reason, *collection_reasons)
        if (child in spans or not spans_truncated) and parents.get(child) != parent:
            raise _Refusal("UNKNOWN", reason, *collection_reasons)
        # A missing endpoint may be beyond the span limit. Check membership where known.
        parent_visible = parent in spans
        if (parent_visible or not spans_truncated) and (state == "collected") != parent_visible:
            raise _Refusal("UNKNOWN", reason, *collection_reasons)
        edge_parents[child] = parent
    if not edges_truncated and parents.keys() - edge_parents.keys():
        raise _Refusal("UNKNOWN", reason, *collection_reasons)

    parent_links = {**parents, **edge_parents}
    visited = set()
    for span_id in parent_links:
        chain = set()
        while span_id in parent_links and span_id not in visited:
            if span_id in chain:
                raise _Refusal("UNKNOWN", reason, *collection_reasons)
            chain.add(span_id)
            span_id = parent_links[span_id]
        visited.update(chain)
    external_parent_verified = not spans_truncated and any(parent not in spans for parent in edge_parents.values())
    return parents, external_parent_verified


def _timestamp(value) -> int | None:
    if _matches(_DECIMAL_NS, value):
        value = int(value)
    if type(value) is int and 0 <= value < 2**64:
        return value
    return None


def _span_bounds(span, reasons: set[str]) -> tuple[int, int]:
    start = _timestamp(span.get("startTimeUnixNano"))
    end = _timestamp(span.get("endTimeUnixNano"))
    if start is None or end is None or start > end:
        raise _Refusal("UNKNOWN", "TIMING_MISSING_OR_INVALID", *reasons)
    return start, end


def _collection_reasons(trace) -> tuple[set[str], bool]:
    codes = trace.get("collectionReasons")
    if not isinstance(codes, list):
        return set(), False
    reasons = set()
    valid = True
    for code in codes:
        if isinstance(code, str) and code in _COLLECTION_REASONS:
            reasons.add(code)
        else:
            valid = False
    return reasons, valid


def _refuse_unresolved_query(trace, approval) -> NoReturn:
    """Check the identifiers available in a compact method_evidence failure."""
    reason = trace["reason"]
    if reason == "HISTORY_NOT_COLLECTED":
        fields = {"traceId"}
    elif reason == "MISSING_TELEMETRY_CONFIG":
        fields = {"traceId", "analysisRunId"}
    else:
        raise _Refusal("UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID")
    if (trace.keys() != fields | {"status", "reason"} or not valid_id(trace.get("traceId"), 32)
            or ("analysisRunId" in fields and not _matches(IDENTIFIER, trace.get("analysisRunId")))):
        raise _Refusal("UNKNOWN", "TRACE_SCOPE_MISSING_OR_INVALID")
    if any(trace[key] != approval[key] for key in fields):
        raise _Refusal("MISMATCH", "TRACE_SCOPE_MISMATCH", reason)
    raise _Refusal("UNKNOWN", reason)


def _rejection_evidence(rows):
    span_ids, reasons = set(), set()
    invalid_identity = False
    for row in rows:
        if not isinstance(row, dict) or not valid_id(row.get("spanId"), 16):
            invalid_identity = True
            continue
        span_ids.add(row["spanId"])
        reason = row.get("reason")
        if isinstance(reason, str) and reason in _REJECTION_REASONS:
            reasons.add(reason)
        else:
            reasons.add("REJECTION_REASON_UNVERIFIED")
    return span_ids, reasons, invalid_identity


def _summarize(trace, approval, span_id):
    if not isinstance(trace, dict):
        raise _Refusal("UNSUPPORTED", "EXPECTED_SINGLE_TRACE")
    # The unwrapped Flow collect result has input fingerprints and a trace summary list.
    if (trace.get("schema") == "jjamtong.flow.v1"
            or {"traceSha256", "spanCount", "startUnixNano", "endUnixNano"} <= trace.keys()
            or (isinstance(trace.get("traces"), list)
                and {"sourceSha256", "logSha256", "buildSha256"} <= trace.keys())):
        raise _Refusal("UNSUPPORTED", "FLOW_SUMMARY")
    if "trace" in trace or "traces" in trace:
        raise _Refusal("UNSUPPORTED", "EXPECTED_SINGLE_TRACE")
    status = trace.get("status")
    if (status == "UNRESOLVED" and "reason" in trace
            and trace.keys() <= {"status", "reason", "traceId", "analysisRunId"}):
        _refuse_unresolved_query(trace, approval)
    reasons, collection_reasons_verified = _collection_reasons(trace)
    limits = reasons & _COLLECTION_LIMITS
    truncated = {key for key in _RECORD_FIELDS
                 if isinstance(trace.get(key), list) and len(trace[key]) > TRACE_RECORD_LIMIT}
    if truncated:
        limits.add("TRACE_LIMIT")
    scope_error = "TRACE_SCOPE_MISSING_OR_INVALID"
    try:
        scope = _scope(trace, scope_error)
    except _Refusal:
        raise _Refusal("UNKNOWN", scope_error, *limits) from None
    if status not in ("OBSERVED", "PARTIAL", "UNRESOLVED", "MISMATCH") or not all(
            isinstance(trace.get(key), list) for key in _RECORD_FIELDS):
        raise _Refusal("UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID", *limits)
    if scope != {key: approval[key] for key in _SCOPE_FIELDS}:
        raise _Refusal("MISMATCH", "TRACE_SCOPE_MISMATCH", *limits)
    rejected_ids, rejection_reasons, invalid_rejection = _rejection_evidence(trace["rejected"][:TRACE_RECORD_LIMIT])
    # A CLI limit does not explain an empty collection summary from a PARTIAL producer.
    if status == "PARTIAL" and not reasons:
        collection_reasons_verified = False
    if not collection_reasons_verified:
        reasons.add("COLLECTION_REASONS_UNVERIFIED")
    reasons.update(rejection_reasons, limits)
    spans = _span_index(trace["spans"][:TRACE_RECORD_LIMIT], approval, reasons, limits)
    edges = trace["edges"][:TRACE_RECORD_LIMIT]
    if not spans and (edges or invalid_rejection):
        raise _Refusal("UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID", *rejection_reasons, *limits)
    if not spans and status == "MISMATCH":
        # Only a rejection within the inspection limit can corroborate the mismatch.
        if "BUILD_IDENTITY_MISMATCH" in rejection_reasons:
            raise _Refusal("MISMATCH", *reasons)
        if "rejected" not in truncated:
            raise _Refusal("UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID", *rejection_reasons, *limits)

    parents, external_parent_verified = _checked_parents(
        spans, edges, reasons, spans_truncated="spans" in truncated, edges_truncated="edges" in truncated,
    )
    if invalid_rejection:
        raise _Refusal("UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID", *reasons)
    conflicts = spans.keys() & rejected_ids
    if conflicts:
        reasons.add("DUPLICATE_SPAN_ID")
    if span_id in conflicts:
        raise _Refusal("UNKNOWN", *reasons)
    if external_parent_verified:
        reasons.add("PARENT_EXTERNAL_OR_NOT_COLLECTED")
    bounds_by_span = {key: _span_bounds(span, reasons) for key, span in spans.items()}
    # A detailed UNRESOLVED response cannot contain accepted spans.
    if spans and (status == "UNRESOLVED" or "NO_MATCHING_SPANS" in reasons):
        raise _Refusal("UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID", *reasons)

    selected_bounds = bounds_by_span.get(span_id)
    children = []
    intervals: list[tuple[int, int]] = []
    if selected_bounds is not None and collection_reasons_verified:
        start, end = selected_bounds
        for child in sorted(child for child, parent in parents.items() if parent == span_id):
            if child in conflicts:
                continue
            left, right = bounds_by_span[child]
            if left < start or right > end:
                reasons.add("CHILD_OUTSIDE_PARENT_INTERVAL")
                continue
            intervals.append((left, right))
            children.append({"spanId": child, "elapsed_ns": right - left})
    # The producer only reports MISMATCH when it has no accepted spans.
    if spans and status == "MISMATCH":
        raise _Refusal("UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID", *reasons)
    # A confirmed cap takes precedence over uncertainty about ancillary reasons.
    if limits:
        raise _Refusal("PARTIAL", *reasons)
    if not collection_reasons_verified:
        if (status == "PARTIAL" and selected_bounds is not None
                and (external_parent_verified or rejection_reasons & _REJECTION_REASONS)):
            raise _Refusal("PARTIAL", *reasons)
        raise _Refusal("UNKNOWN", *reasons)
    if selected_bounds is None:
        missing = "SELECTED_SPAN_NOT_COLLECTED" if spans else "NO_MATCHING_SPANS"
        raise _Refusal("UNKNOWN", missing, *reasons)
    start, end = selected_bounds
    return {
        "status": "PARTIAL" if reasons else "AVAILABLE",
        "reasons": sorted(reasons),
        "source": {"kind": "method_evidence query", "traceStatus": status, **approval},
        "spanId": span_id,
        "elapsed_ns": end - start,
        **child_span_coverage((start, end), intervals),
        "children": children,
    }


def _inspect(stream: BinaryIO | None, approval, span_id):
    if stream is None:
        raise _Refusal("UNKNOWN", "TRACE_INPUT_MISSING")
    data = bytearray()
    try:
        fd = stream.fileno()
        # A nonblocking read that would wait raises, while an empty read confirms EOF.
        while len(data) <= MAX_BYTES:
            chunk = os.read(fd, min(64 * 1024, MAX_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
    except PermissionError:
        raise _Refusal("DENIED", "TRACE_READ_DENIED") from None
    except (OSError, ValueError):
        raise _Refusal("UNKNOWN", "TRACE_READ_FAILED") from None
    if not data:
        raise _Refusal("UNKNOWN", "TRACE_INPUT_MISSING")
    if len(data) > MAX_BYTES:
        raise _Refusal("PARTIAL", "TRACE_BYTES")
    if sha256(data).hexdigest() != approval["traceSha256"]:
        raise _Refusal("MISMATCH", "TRACE_DIGEST_MISMATCH")
    return _summarize(_decode(data, "TRACE_JSON_INVALID"), approval, span_id)


class _ArchiveArguments(argparse.ArgumentParser):
    def error(self, message):
        raise _Refusal("UNKNOWN", "INVALID_ARGUMENTS")


def main(argv=None):
    parser = _ArchiveArguments(
        description="Summarize immediate child timing in one approved archived Trace.",
        allow_abbrev=False,
    )
    parser.add_argument("--approval", action="append", help="Separately supplied read approval as inline JSON")
    parser.add_argument("--span-id", action="append", help="Span ID to inspect")
    try:
        args = parser.parse_args(argv)
        approvals = args.approval or [None]
        span = args.span_id or [None]
        if len(approvals) != 1 or len(span) != 1:
            raise _Refusal("UNKNOWN", "INVALID_ARGUMENTS")
        approval = _authorize(approvals[0], span[0])
        result = _inspect(getattr(sys.stdin, "buffer", None), approval, span[0])
    except _Refusal as refusal:
        result = refusal.result
    print(json.dumps(result, indent=2))
    return 0 if "children" in result else 2


if __name__ == "__main__":
    raise SystemExit(main())
