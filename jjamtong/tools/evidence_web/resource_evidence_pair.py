"""Pair preauthorized resource evidence for one request and resource generation."""

from collections.abc import Mapping
from typing import Optional, TypedDict, Union, cast


__all__ = ["query_resource_evidence_pair"]

_IDENTITY = ("organization", "environment", "request", "build", "deployment", "generation")
_TARGET_FIELDS = {*_IDENTITY, "resource"}
_ORIGINS = ("recorded", "synthetic")
_GAPS = {
    "missing": "evidence_missing",
    "unknown": "evidence_unresolved",
    "partial": "incomplete_coverage",
    "unsupported": "unsupported_evidence",
    "conflict": "conflicting_evidence",
}
_Target = dict[str, Union[str, list[str]]]


class _EvidenceDetails(TypedDict, total=False):
    reason: str
    field: str
    known_at: int
    source: str
    reference: str
    origin: str
    count: int


class _Evidence(_EvidenceDetails):
    status: str


class _Pair(TypedDict):
    target: _Target
    valid_at: int
    known_at: int
    observation: _Evidence
    declaration: _Evidence


def _plain_text(value: object) -> Optional[str]:
    # Check the actual type before reading the base string without subclass methods.
    if issubclass(type(value), str):
        return str.__str__(cast(str, value))
    return None


def _target(value: object) -> Union[_Target, str]:
    if value is None:
        return "incomplete_target"
    if not issubclass(type(value), Mapping):
        return "target_shape"
    fields = cast(Mapping[object, object], value)
    if any(type(key) is not str or key not in _TARGET_FIELDS for key in fields):
        return "target_shape"

    identity: dict[str, str] = {}
    for field in _IDENTITY:
        item = fields.get(field)
        if item is None:
            continue
        plain = _plain_text(item)
        if plain is None:
            return "target_shape"
        identity[field] = plain

    resource = fields.get("resource")
    if resource is None:
        resource = ()
    if not issubclass(type(resource), (tuple, list)):
        return "resource_shape"
    sequence = cast(Union[tuple[object, ...], list[object]], resource)
    if len(sequence) > 3:
        return "resource_shape"
    parts: list[str] = []
    for part in sequence:
        if part is None:
            continue
        plain = _plain_text(part)
        if plain is None:
            return "resource_shape"
        parts.append(plain)

    if len(identity) != len(_IDENTITY) or any(not item.strip() for item in identity.values()):
        return "incomplete_target"
    if len(parts) != 3 or any(not part.strip() for part in parts):
        return "incomplete_resource"
    return {**identity, "resource": parts}


def _target_error(reason: str) -> _Evidence:
    status = "unknown" if reason in ("incomplete_target", "incomplete_resource") else "unsupported"
    return {"status": status, "reason": reason}


def _times(at: object, cutoff: object, *, scope: str) -> Union[tuple[int, int], _Evidence]:
    if type(at) is int and type(cutoff) is int:
        if at <= cutoff:
            return at, cutoff
    elif (at is None or type(at) is int) and (cutoff is None or type(cutoff) is int):
        return {"status": "unknown", "reason": f"missing_{scope}_time"}
    return {"status": "unsupported", "reason": f"invalid_{scope}_time"}


def _snapshot(snapshot: object, target: _Target, valid_at: int, known_at: int, *,
              observation: bool) -> _Evidence:
    if snapshot is None:
        return {"status": "missing", "reason": "snapshot_missing"}
    if not issubclass(type(snapshot), Mapping):
        return {"status": "unsupported", "reason": "snapshot_shape"}
    fields = cast(Mapping[object, object], snapshot)
    if any(type(key) is not str for key in fields):
        return {"status": "unsupported", "reason": "snapshot_shape"}
    raw_status = fields.get("status")
    status = _plain_text(raw_status)
    if status is None and raw_status is not None:
        return {"status": "unsupported", "reason": "snapshot_status"}
    if status == "restricted":
        return {"status": "restricted"}
    if status is not None and not status.strip():
        status = None
    expected = ("complete",) if observation else ("valid", "withdrawn")
    if status is not None and status not in expected and status not in _GAPS:
        return {"status": "unsupported", "reason": "snapshot_status"}

    selected = _target(fields.get("target"))
    if isinstance(selected, str):
        return _target_error(selected)
    for field in (*_IDENTITY, "resource"):
        if selected[field] != target[field]:
            return {"status": "mismatch", "reason": "different_target", "field": field}

    at = fields.get("valid_at")
    cutoff = fields.get("known_at")
    times = _times(at, cutoff, scope="snapshot")
    if isinstance(times, dict) and times["status"] == "unsupported":
        return times
    earliest_cutoff = valid_at if observation else known_at
    if (type(at) is int and at != valid_at) or (
        type(cutoff) is int and not earliest_cutoff <= cutoff <= known_at
    ):
        return {"status": "mismatch", "reason": "different_snapshot_time"}

    if status is None or (status in _GAPS and status != "partial"):
        if isinstance(times, dict):
            return times
        if status is None:
            return {"status": "unknown", "reason": "missing_snapshot_status"}
        return {"status": status, "reason": _GAPS[status]}

    # Validate the selected status's fields before reporting an incomplete snapshot.
    provenance: list[str] = []
    for key in ("source", "reference", "origin"):
        item = fields.get(key)
        plain = _plain_text(item)
        if plain is None and item is not None:
            return {"status": "unsupported", "reason": "provenance_shape"}
        provenance.append(plain if plain is not None and plain.strip() else "")
    source, reference, origin = provenance
    if origin and origin not in _ORIGINS:
        return {"status": "unsupported", "reason": "provenance_shape"}

    complete_observation = observation and status == "complete"
    count = fields.get("count") if complete_observation else None
    if count is not None and (type(count) is not int or count < 0):
        return {"status": "unsupported", "reason": "invalid_observation_count"}
    if isinstance(times, dict):
        return times
    if status != "partial" and not all(provenance):
        return {"status": "unknown", "reason": "missing_provenance"}

    result: _Evidence = {"status": status, "known_at": times[1]}
    if source:
        result["source"] = source
    if reference:
        result["reference"] = reference
    if origin:
        result["origin"] = origin

    if status == "partial":
        result["reason"] = _GAPS[status]
    elif complete_observation:
        if count is None:
            return {"status": "unknown", "reason": "missing_observation_count"}
        result["status"] = "observed" if count else "empty"
        result["count"] = count
    return result


def query_resource_evidence_pair(
    target: object, *, authorized_target: object, valid_at: object = None,
    known_at: object = None, observation: object = None, declaration: object = None,
) -> Union[_Pair, _Evidence]:
    """Return independent observation and declaration results for one target.

    ``target`` is a mapping with nonblank strings for ``organization``,
    ``environment``, ``request``, ``build``, ``deployment`` and ``generation``.
    ``resource`` is a tuple or list of three nonblank strings (provider scope,
    resource type, native ID). Mapping keys are plain strings. String values
    are read as literal text, including when supplied as string subclasses.
    Call once for each generation. Pass the exact ``authorized_target`` from the
    caller's current authorization decision for the request and generation.
    The caller also authorizes each source result.

    ``valid_at`` is the request execution time and ``known_at`` is the
    investigation cutoff. Both use integer ticks on the same clock, with the
    cutoff at or after execution. Each snapshot is a mapping with its own
    ``target``, ``valid_at``, ``known_at`` and ``status``. The execution time
    must match on both sides. The observation snapshot cutoff may be anywhere
    from execution through the investigation cutoff, inclusive, and is returned
    with its evidence. The declaration snapshot must use the exact investigation
    cutoff.

    A ``complete`` observation requires a nonnegative integer ``count``. Zero
    yields ``empty`` and a positive count yields ``observed``. A declaration
    uses ``valid`` or ``withdrawn`` as determined by its source query. These
    conclusions require opaque ``source`` and ``reference`` strings and an
    ``origin`` of ``recorded`` or ``synthetic``. The reference identifies the
    authorized source result, including a completed read with zero matches.
    A withdrawal describes the declaration alone. Resource lifecycle and
    health require independent evidence.

    A missing snapshot (``None``) yields ``missing``. A scoped snapshot can
    report ``missing``, ``partial``, ``unknown``, ``conflict`` or ``unsupported``
    without a count or a conclusion. A ``partial`` result includes its cutoff
    and each valid provenance field (``source``, ``reference``, ``origin``).
    Missing or blank fields are omitted. For example, a ``recorded`` origin
    remains visible when the reference is missing and the result stays
    ``partial``. Malformed provenance yields ``unsupported`` without provenance
    details. A source can report ``restricted`` without supplying any selectors
    or exposing any evidence. Incomplete selectors and missing fields
    required for a conclusion, including times or the complete count, yield
    ``unknown``. Incompatible types, reversed times and negative counts yield
    ``unsupported``. Once the snapshot target matches, check for invalid
    time types or reversed times, then compare each supplied time with the
    query even if the other time is missing. A time mismatch takes precedence
    over evidence details. Report an omitted, null or blank status as
    ``unknown/missing_snapshot_status`` once the target and both times match
    the query. Incompatible fields required for the snapshot
    status take precedence over missing time, provenance or count.
    Input and authority failures for the requested target
    return only a top-level status and, where applicable, a reason. Otherwise
    the result includes the target with ``resource`` normalized to a list,
    both query times and the two evidence results. Source querying and policy
    evaluation belong to the caller.

    Example using synthetic evidence::

        from jjamtong.tools.evidence_web.resource_evidence_pair import query_resource_evidence_pair

        target = dict(organization="example", environment="test", request="r1",
                      build="b2", deployment="d3", resource=("site", "queue", "q4"),
                      generation="g1")
        scope = dict(target=target, valid_at=10, origin="synthetic")
        observed = dict(scope, known_at=12, status="complete", count=1,
                        source="monitor", reference="observation-1")
        withdrawn = dict(scope, known_at=15, status="withdrawn",
                         source="registry", reference="declaration-2")
        pair = query_resource_evidence_pair(
            target, authorized_target=target, valid_at=10, known_at=15,
            observation=observed, declaration=withdrawn)
        assert "status" not in pair
        assert pair["observation"]["status"] == "observed"
        assert pair["declaration"]["status"] == "withdrawn"
    """
    selected = _target(target)
    if isinstance(selected, str):
        return _target_error(selected)
    if _target(authorized_target) != selected:
        return {"status": "restricted"}
    times = _times(valid_at, known_at, scope="query")
    if isinstance(times, dict):
        return times
    at, cutoff = times

    return {
        "target": selected, "valid_at": at, "known_at": cutoff,
        "observation": _snapshot(observation, selected, at, cutoff, observation=True),
        "declaration": _snapshot(declaration, selected, at, cutoff, observation=False),
    }
