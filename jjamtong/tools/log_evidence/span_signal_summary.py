"""Summarize two independent signals for one span in a preselected scope."""

from jjamtong.tools.method_evidence.evidence import valid_id

__all__ = ("summarize_span_signals",)

_CONTEXT_STATES = {
    (True, True): ("valid",),
    (True, False): ("trace_only",),
    (False, True): ("span_unresolved",),
    (False, False): ("missing", "invalid"),
}


def summarize_span_signals(trace_id, span_id, *, span=None, log_records=None, log_coverage: object = "unknown"):
    """Return the span's error flag and the count of matching error-level logs.

    The caller must first authorize and select the span and logs for one
    build and request scope, including tenant, source, telemetry configuration
    and time range as applicable. When using ``correlate`` to select log
    provenance, leave its trace and span filters unset so this function
    receives rows with unresolved context too. Pass only approved rows in
    ``log_records`` and preserve coverage separately from the selected list.
    Use ``partial`` when collection, normalization, or provenance selection
    drops data that could belong to the requested scope. For example, a log
    with a missing or invalid telemetry configuration fingerprint can leave
    a gap. A valid fingerprint for a different configuration establishes an
    exclusion. ``correlate`` reports both as configuration mismatches,
    so determine coverage before discarding rows. Use ``complete`` only
    after confirming coverage through selection. A ``MATCHED`` selection may
    still be partial.

    Use built-in strings with nonzero lowercase hexadecimal IDs (32 characters
    for a trace, 16 for a span). ``span`` is one built-in dict with ``traceId``,
    ``spanId`` and an optional built-in boolean ``error`` backed by an observed
    status. Leave ``error`` absent or set it to ``None`` if that status cannot
    be established. For example, ``read_otlp`` can default a missing status to
    ``False``. Preserve status presence from the source before using its
    boolean output. ``log_records`` is a built-in list in the shape returned by
    ``normalize_export(...)["records"]``, with built-in dicts for each row and
    its ``context`` and ``severity``. ``context.state`` must be a built-in
    string consistent with the available IDs. ``None`` denotes absent input
    for either signal. Raw exports and aggregate receipts are unsupported.
    Only built-in string keys can designate fields in these dictionaries.
    Other keys and unused fields are ignored.

    ``spanError`` is the supplied boolean flag or ``None`` for unknown status.
    ``errorLogCount`` counts observed log records with both IDs equal and
    integer severity 17 through 24. Duplicate entries count separately.
    ``log_coverage`` accepts the built-in strings ``complete``, ``partial``,
    ``missing``, and ``unknown``. Only a complete selection can return zero.
    A positive count with partial or unknown coverage is a lower bound.
    Invalid log rows and invalid context reduce complete coverage to partial.
    Rows whose context rules out a match are skipped before severity validation.
    For the remaining rows, invalid or unspecified severity (0), or an error
    severity with unresolved context, also reduces complete coverage to partial.
    The result contains only summary values and fixed diagnostics.

    For example, with a caller-confirmed empty log collection::

        >>> from jjamtong.tools.log_evidence.span_signal_summary import summarize_span_signals
        >>> trace, segment = "1" * 32, "2" * 16
        >>> summary = summarize_span_signals(
        ...     trace, segment, span={"traceId": trace, "spanId": segment, "error": True},
        ...     log_records=[], log_coverage="complete")
        >>> summary["spanError"], summary["errorLogCount"]
        (True, 0)

    If an unverified row was excluded and the span status is unknown::

        >>> summary = summarize_span_signals(
        ...     trace, segment, span={"traceId": trace, "spanId": segment},
        ...     log_records=[], log_coverage="partial")
        >>> summary["spanStatus"], summary["logCoverage"], summary["errorLogCount"]
        ('unknown', 'partial', None)
    """
    if not _valid_context_id(trace_id, 32) or not _valid_context_id(span_id, 16):
        return {"spanStatus": "unsupported", "spanError": None, "logCoverage": "unsupported",
                "errorLogCount": None, "reasons": ["INVALID_TARGET_CONTEXT"]}

    span_status, span_error, span_reason = _span_signal(span, trace_id, span_id)
    coverage, count, reasons = _log_signal(log_records, log_coverage, trace_id, span_id)
    if span_reason:
        reasons.add(span_reason)
    return {"spanStatus": span_status, "spanError": span_error, "logCoverage": coverage,
            "errorLogCount": count, "reasons": sorted(reasons)}


def _valid_context_id(value: object, size: int) -> bool:
    return type(value) is str and valid_id(value, size)


def _metadata_field(metadata, name: str):
    for key, value in metadata.items():
        if type(key) is str and key == name:
            return value
    return None


def _span_signal(span, trace_id, span_id):
    if span is None:
        return "missing", None, "SPAN_MISSING"
    if type(span) is not dict:
        return "unsupported", None, "INVALID_SPAN_CONTEXT"
    actual_trace = _metadata_field(span, "traceId")
    actual_span = _metadata_field(span, "spanId")
    if not _valid_context_id(actual_trace, 32) or not _valid_context_id(actual_span, 16):
        return "unsupported", None, "INVALID_SPAN_CONTEXT"
    if (actual_trace, actual_span) != (trace_id, span_id):
        return "unmatched", None, "SPAN_CONTEXT_MISMATCH"
    error = _metadata_field(span, "error")
    if error is None:
        return "unknown", None, "SPAN_ERROR_UNKNOWN"
    if type(error) is not bool:
        return "unsupported", None, "INVALID_SPAN_ERROR"
    return "observed", error, None


def _log_signal(records, coverage: object, trace_id, span_id):
    if type(coverage) is not str or coverage not in ("complete", "partial", "missing", "unknown"):
        return "unsupported", None, {"INVALID_LOG_COVERAGE"}
    if records is None:
        return "missing", None, {"LOG_RECORDS_MISSING"}
    if type(records) is not list:
        return "unsupported", None, {"INVALID_LOG_RECORDS"}
    if coverage == "missing":
        if records:
            return "unsupported", None, {"LOG_COVERAGE_CONFLICT"}
        return "missing", None, {"LOG_RECORDS_MISSING"}

    count, reasons = 0, set()
    for record in records:
        match, reason = _error_log_matches(record, trace_id, span_id)
        count += match
        if reason:
            reasons.add(reason)
    if reasons and coverage == "complete":
        coverage = "partial"
    return coverage, count if count or coverage == "complete" else None, reasons


def _error_log_matches(record, trace_id, span_id):
    if type(record) is not dict:
        return False, "INVALID_LOG_RECORD"
    context = _metadata_field(record, "context")
    if type(context) is not dict:
        return False, "INVALID_LOG_CONTEXT"
    trace = _metadata_field(context, "traceId")
    span = _metadata_field(context, "spanId")
    state = _metadata_field(context, "state")
    if (type(state) is not str or
            (trace is not None and not _valid_context_id(trace, 32)) or
            (span is not None and not _valid_context_id(span, 16)) or
            state not in _CONTEXT_STATES[(trace is not None, span is not None)]):
        return False, "INVALID_LOG_CONTEXT"
    if trace not in (None, trace_id) or span not in (None, span_id):
        return False, None

    severity = _metadata_field(record, "severity")
    number = _metadata_field(severity, "number") if type(severity) is dict else None
    if type(number) is not int or not 0 <= number <= 24:
        return False, "INVALID_LOG_SEVERITY"
    if number == 0:
        return False, "LOG_SEVERITY_UNKNOWN"
    if number < 17:
        return False, None
    if trace is None or span is None:
        return False, "LOG_CONTEXT_UNRESOLVED"
    return True, None
