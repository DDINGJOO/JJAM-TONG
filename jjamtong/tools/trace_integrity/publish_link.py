"""Compare already authorized, normalized messaging observations without reading captures."""
import re

_MAX_LINKS = 1024


def _record(value, fields):
    # Normalized JSON objects only. Do not run mapping hooks during comparison.
    return (type(value) is dict and len(value) <= len(fields)
            and all(type(key) is str and key in fields for key in value))


def _identity(record):
    trace, span = record.get("traceId"), record.get("spanId")
    if (type(trace) is str and re.fullmatch("[0-9a-f]{32}", trace) and trace != "0" * 32
            and type(span) is str and re.fullmatch("[0-9a-f]{16}", span) and span != "0" * 16):
        return trace, span
    return None


def _span(value):
    if not _record(value, ("traceId", "spanId", "status", "links")):
        return None, "INVALID", None
    status = value.get("status", "UNSET")
    if type(status) is not str or status not in ("OK", "ERROR", "UNSET"):
        status = "INVALID"
    return _identity(value), status, value


def _direction(source, target):
    if "links" not in source:
        return "MISSING"
    links = source["links"]
    if type(links) is not list:
        return "INVALID_LINKS"
    if len(links) > _MAX_LINKS:
        return "LIMIT"
    if not links:
        return "EMPTY"
    seen = set()
    for link in links:
        if not _record(link, ("traceId", "spanId")):
            return "INVALID_LINKS"
        pair = _identity(link)
        if pair is None:
            return "INVALID_LINKS"
        seen.add(pair)
    if len(seen) != len(links):
        return "DUPLICATE"
    if target in seen:
        return "MATCH"
    if any(span == target[1] for _, span in seen):
        return "OTHER_TRACE"
    return "NO_MATCH"


def compare_publish_link(publish, process):
    """Check an explicit processing-to-publication link, never infer causality.

    The caller supplies two distinct, authorized spans as plain JSON dicts,
    each with nonzero lowercase hexadecimal traceId (32) and spanId (16).
    Optional status is OK, ERROR or UNSET. Optional links is a plain list of
    up to 1024 dicts containing only traceId and spanId. No extra fields.
    Omission differs from an empty list. Repeated pairs or invalid entries
    invalidate that direction. The reverse direction never substitutes for
    a forward match. Status and link evidence are evaluated separately.
    Only MATCH in processToPublish confirms the requested direction.

    >>> ref = {"traceId": "a" * 32, "spanId": "b" * 16}
    >>> work = {"traceId": "c" * 32, "spanId": "d" * 16, "links": [ref]}
    >>> compare_publish_link(dict(ref, status="OK"), dict(work, status="ERROR"))
    {'publishStatus': 'OK', 'processStatus': 'ERROR', 'processToPublish': 'MATCH', 'publishToProcess': 'MISSING'}
    """
    pub_id, pub_status, pub = _span(publish)
    job_id, job_status, job = _span(process)
    if pub_id is None or job_id is None:
        forward = reverse = "INVALID_SPAN"
    elif pub_id == job_id:
        forward = reverse = "SAME_SPAN"
    else:
        forward = _direction(job, pub_id)
        reverse = _direction(pub, job_id)
    return dict(publishStatus=pub_status, processStatus=job_status,
                processToPublish=forward, publishToProcess=reverse)
