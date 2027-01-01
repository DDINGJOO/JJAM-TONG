"""Read synthetic SIEM snapshots using integer UTC seconds and opaque references."""

from collections.abc import Mapping
from operator import itemgetter
from typing import NamedTuple

from .event_correction import _review_corrections, _valid_pair


_EVENT_FIELDS = frozenset({"source", "reference", "occurredAt", "knownAt"})


class Scope(NamedTuple):
    organization: str
    environment: str
    service: str


def _valid_asset(value):
    return (isinstance(value, (list, tuple)) and len(value) == 3
            and all(isinstance(part, str) and part.strip() for part in value))


def query_security_events(events, permissions, scope, start, end, known_at, *,
                          coverage="unknown", reference=None, source=None,
                          deduplicate=False, limit=None, source_coverage=None,
                          known_since=None, list_source=None, list_sources=None,
                          latest_first=False, list_pairs=None, order_by="occurredAt",
                          min_delay=None, max_delay=None, per_source_limit=None,
                          per_pair_limit=None, per_reference_limit=None,
                          per_occurrence_limit=None, per_known_limit=None,
                          per_delay_limit=None, per_source_occurrence_limit=None,
                          per_source_known_limit=None, per_source_delay_limit=None,
                          per_pair_known_limit=None, per_pair_occurrence_limit=None,
                          per_pair_delay_limit=None, source_max_delay=None,
                          source_min_delay=None, source_known_since=None, source_known_until=None,
                          source_occurred_from=None, source_occurred_until=None,
                          source_limits=None, pair_limits=None, pair_max_delay=None,
                          pair_min_delay=None, pair_known_since=None, pair_known_until=None,
                          pair_occurred_from=None, pair_occurred_until=None, pair_delays=None,
                          pair_known_times=None, pair_occurred_times=None, _resource=None,
                          _outside_window=None):
    """Read [start, end) with current access and the original knowledge cutoff.

    By default, include events known by known_at. To read late arrivals,
    supply an earlier integer known_since for the interval (known_since, known_at].
    With source and knownAt access, source_known_since and source_known_until
    narrow the common window with inclusive lower and upper bounds. Each
    supplied mapping must be nonempty and map nonblank source names to integer
    UTC timestamps no later than known_at. Unlisted sources keep the common window.
    With reference access as well, pair_known_since and pair_known_until narrow
    this window with inclusive lower and upper bounds. Each maps nonblank
    (source, reference) pairs to integer UTC timestamps no later than known_at.
    Supplied mappings must be nonempty. Unlisted pairs keep the common and source bounds.
    With the same access, pair_known_times selects exact knownAt values within
    those windows for listed pairs only. Supply a nonempty mapping from nonblank
    (source, reference) pairs to nonempty sets or frozensets of integer UTC
    timestamps no later than known_at.
    With source and occurredAt access, source_occurred_from and source_occurred_until
    intersect [start, end) with inclusive lower and exclusive upper bounds.
    Each supplied mapping must be nonempty and map nonblank source names to
    integer UTC timestamps. Unlisted sources retain [start, end).
    With reference access as well, pair_occurred_from and pair_occurred_until
    narrow this window with inclusive lower and exclusive upper bounds. Each
    supplied mapping must be nonempty and map nonblank (source, reference)
    pairs to integer UTC timestamps. Unlisted pairs keep the common and source bounds.
    With the same access, pair_occurred_times selects exact occurredAt values
    within those windows for listed pairs only. Supply a nonempty mapping from
    nonblank pairs to nonempty sets or frozensets of integer UTC timestamps.
    With access to both timestamps, min_delay and max_delay set inclusive
    bounds on knownAt minus occurredAt in seconds before applying the limit.
    With source access as well, source_min_delay and source_max_delay set
    inclusive lower and upper bounds. Each maps nonblank source names to
    nonnegative integer seconds and must be nonempty when supplied.
    Global bounds still apply to every source.
    With access to all four fields, pair_min_delay and pair_max_delay set
    inclusive lower and upper bounds for each (source, reference) pair. Supply a nonempty
    mapping from pairs of nonblank strings to nonnegative integer seconds.
    With the same access, pair_delays further limits each listed pair to
    exact delays (knownAt minus occurredAt). Supply a nonempty mapping from
    pairs to nonempty sets or frozensets of nonnegative integer seconds.
    Unlisted pairs retain all existing bounds.
    The caller supplies coverage for this window and a trusted current grant per
    scope. A grant must cover both connectors and every projected field. Reopen
    a reference with source and reference using fresh grants whose references
    are (original source, reference) pairs. Legacy string grants require a
    unique source per reference in the window and cannot authorize a pair.
    Use list_source alone for one source or list_sources alone for a nonempty
    set or frozenset of sources. Each listed source requires a pair grant.
    Alternatively, list_pairs selects a nonempty set or frozenset of granted
    (source, reference) pairs without combining their components.
    The source_coverage mapping is required for these lists and optional for
    pair reopens. Report the first incomplete coverage, checking the global
    window first and then selected sources in lexical order. A missing source
    is a gap, even for an empty result.
    Omit grant["fields"] for all four origin fields or supply a nonempty
    set or frozenset of those names. Replica metadata and payloads are excluded.
    With deduplicate=True, each visible source/reference pair counts once.
    Both original timestamps must agree across copies of the same pair.
    Sort by occurredAt, reference, source, then knownAt in ascending order.
    With knownAt field access, order_by="knownAt" swaps the two timestamp keys.
    With both timestamps, order_by="delay" sorts by knownAt minus occurredAt,
    then reference, source and occurredAt. With source access, order_by="source"
    sorts by source, occurredAt, reference and knownAt in ascending order.
    With reference access, order_by="referenceThenTime" sorts by reference, occurredAt,
    source and knownAt. latest_first reverses only the primary key.
    With source and reference access, per_pair_limit caps sorted rows per pair.
    With the same access, pair_limits further caps individual pairs. Supply a
    nonempty mapping from (source, reference) tuples of nonblank strings to
    positive integers. Unlisted pairs keep the common limit, if any.
    Next, per_reference_limit caps rows across sources for each visible reference.
    Then per_source_limit caps rows per source with source access.
    With the same access, source_limits can further cap individual sources.
    Supply a nonempty mapping from nonblank source names to positive integers.
    Unlisted sources keep the common limit, if any.
    With occurredAt access, per_occurrence_limit caps rows per occurrence
    second across sources. With knownAt access, per_known_limit then caps rows
    per knowledge timestamp across sources. With both timestamps, per_delay_limit
    then caps rows per distinct delay in seconds. With source and occurredAt
    access, per_source_occurrence_limit then caps rows for each source and
    occurrence second. With source and knownAt access, per_source_known_limit
    then caps rows for each source and knowledge timestamp. With source and
    both timestamps, per_source_delay_limit caps rows for each source and
    delay in seconds. With source, reference and knownAt access, per_pair_known_limit
    then caps rows for each source/reference pair and knowledge timestamp.
    With source, reference and occurredAt access, per_pair_occurrence_limit
    then caps rows for each pair and occurrence second. With access to source,
    reference and both timestamps, per_pair_delay_limit then caps rows for
    each pair and delay in seconds before the overall limit.
    All limits must be positive integers. Count refers to returned rows
    and status is truncated only when more rows remain.
    """
    if (type(latest_first) is not bool or type(order_by) is not str
            or order_by not in ("occurredAt", "knownAt", "delay", "source", "referenceThenTime")):
        return {"status": "restricted"}
    if not isinstance(scope, Scope) or not all(
        isinstance(part, str) and part.strip() for part in scope
    ):
        return {"status": "restricted"}
    grant = permissions.get(scope, {})
    if grant.get("original") is not True or grant.get("current") is not True:
        return {"status": "restricted"}
    if grant.get("mapped") is not True:
        return {"status": "mapping_unknown"}
    fields = grant.get("fields", _EVENT_FIELDS)
    if not isinstance(fields, (set, frozenset)) or not fields or not fields <= _EVENT_FIELDS:
        return {"status": "restricted"}
    if (order_by == "knownAt" or per_known_limit is not None) and "knownAt" not in fields:
        return {"status": "restricted"}
    if per_occurrence_limit is not None and "occurredAt" not in fields:
        return {"status": "restricted"}
    if (order_by == "referenceThenTime" or per_reference_limit is not None) and (
            "reference" not in fields):
        return {"status": "restricted"}
    if "source" not in fields and (
            order_by == "source" or per_source_limit is not None or source_limits is not None):
        return {"status": "restricted"}
    if (per_pair_limit is not None or pair_limits is not None) and not (
            {"source", "reference"} <= fields):
        return {"status": "restricted"}
    if (per_source_occurrence_limit is not None or source_occurred_from is not None
            or source_occurred_until is not None) and not (
            {"source", "occurredAt"} <= fields):
        return {"status": "restricted"}
    if (per_source_known_limit is not None or source_known_since is not None
            or source_known_until is not None) and not {"source", "knownAt"} <= fields:
        return {"status": "restricted"}
    if (per_source_delay_limit is not None or source_max_delay is not None
            or source_min_delay is not None) and not {"source", "occurredAt", "knownAt"} <= fields:
        return {"status": "restricted"}
    if (per_pair_known_limit is not None or pair_known_since is not None
            or pair_known_until is not None or pair_known_times is not None) and not (
            {"source", "reference", "knownAt"} <= fields):
        return {"status": "restricted"}
    if (per_pair_occurrence_limit is not None or pair_occurred_from is not None
            or pair_occurred_until is not None or pair_occurred_times is not None) and not (
            {"source", "reference", "occurredAt"} <= fields):
        return {"status": "restricted"}
    if (per_pair_delay_limit is not None or pair_max_delay is not None
            or pair_min_delay is not None or pair_delays is not None) and not _EVENT_FIELDS <= fields:
        return {"status": "restricted"}
    uses_delay = (order_by == "delay" or min_delay is not None or max_delay is not None
                  or per_delay_limit is not None)
    if uses_delay and not {"occurredAt", "knownAt"} <= fields:
        return {"status": "restricted"}
    if any(type(t) is not int for t in (start, end, known_at)) or start >= end:
        raise ValueError("Invalid time window")
    if known_since is not None and (type(known_since) is not int or known_since >= known_at):
        raise ValueError("known_since must be an integer earlier than known_at")
    for option, bounds in (("source_occurred_from", source_occurred_from),
                           ("source_occurred_until", source_occurred_until)):
        if bounds is None:
            continue
        if not isinstance(bounds, Mapping) or not bounds or any(
            not isinstance(name, str) or not name.strip() or type(bound) is not int
            for name, bound in bounds.items()
        ):
            raise ValueError(f"{option} must map nonblank sources to integers")
    for option, bounds in (("source_known_since", source_known_since),
                           ("source_known_until", source_known_until)):
        if bounds is None:
            continue
        if not isinstance(bounds, Mapping) or not bounds or any(
            not isinstance(name, str) or not name.strip() or type(bound) is not int or bound > known_at
            for name, bound in bounds.items()
        ):
            raise ValueError(f"{option} must map nonblank sources to integers <= known_at")
    for option, bounds, ceiling in (("pair_known_since", pair_known_since, known_at),
                                    ("pair_known_until", pair_known_until, known_at),
                                    ("pair_occurred_from", pair_occurred_from, None),
                                    ("pair_occurred_until", pair_occurred_until, None)):
        if bounds is None:
            continue
        if not isinstance(bounds, Mapping) or not bounds or any(
            not isinstance(pair, tuple) or len(pair) != 2
            or not all(isinstance(part, str) and part.strip() for part in pair)
            or type(bound) is not int or (ceiling is not None and bound > ceiling)
            for pair, bound in bounds.items()
        ):
            suffix = " <= known_at" if ceiling is not None else ""
            raise ValueError(f"{option} must map nonblank (source, reference) pairs to integers{suffix}")
    for option, selections, ceiling in (("pair_known_times", pair_known_times, known_at),
                                        ("pair_occurred_times", pair_occurred_times, None)):
        if selections is None:
            continue
        if not isinstance(selections, Mapping) or not selections or any(
            not isinstance(pair, tuple) or len(pair) != 2
            or not all(isinstance(part, str) and part.strip() for part in pair)
            or not isinstance(times, (set, frozenset)) or not times
            or any(type(value) is not int or (ceiling is not None and value > ceiling)
                   for value in times)
            for pair, times in selections.items()
        ):
            suffix = " <= known_at" if ceiling is not None else ""
            raise ValueError(f"{option} must map nonblank (source, reference) pairs "
                             f"to nonempty sets of integers{suffix}")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer")
    if per_source_limit is not None and (type(per_source_limit) is not int or per_source_limit < 1):
        raise ValueError("per_source_limit must be a positive integer")
    if source_limits is not None and (
        not isinstance(source_limits, Mapping) or not source_limits or any(
            not isinstance(name, str) or not name.strip() or type(cap) is not int or cap < 1
            for name, cap in source_limits.items()
        )
    ):
        raise ValueError("source_limits must map nonblank sources to positive integers")
    if per_pair_limit is not None and (type(per_pair_limit) is not int or per_pair_limit < 1):
        raise ValueError("per_pair_limit must be a positive integer")
    if pair_limits is not None and (
        not isinstance(pair_limits, Mapping) or not pair_limits or any(
            not isinstance(pair, tuple) or len(pair) != 2
            or not all(isinstance(part, str) and part.strip() for part in pair)
            or type(cap) is not int or cap < 1
            for pair, cap in pair_limits.items()
        )
    ):
        raise ValueError("pair_limits must map nonblank (source, reference) pairs to positive integers")
    if per_reference_limit is not None and (
            type(per_reference_limit) is not int or per_reference_limit < 1):
        raise ValueError("per_reference_limit must be a positive integer")
    if per_occurrence_limit is not None and (
            type(per_occurrence_limit) is not int or per_occurrence_limit < 1):
        raise ValueError("per_occurrence_limit must be a positive integer")
    if per_known_limit is not None and (type(per_known_limit) is not int or per_known_limit < 1):
        raise ValueError("per_known_limit must be a positive integer")
    if per_delay_limit is not None and (type(per_delay_limit) is not int or per_delay_limit < 1):
        raise ValueError("per_delay_limit must be a positive integer")
    if per_source_occurrence_limit is not None and (
            type(per_source_occurrence_limit) is not int or per_source_occurrence_limit < 1):
        raise ValueError("per_source_occurrence_limit must be a positive integer")
    if per_source_known_limit is not None and (
            type(per_source_known_limit) is not int or per_source_known_limit < 1):
        raise ValueError("per_source_known_limit must be a positive integer")
    if per_source_delay_limit is not None and (
            type(per_source_delay_limit) is not int or per_source_delay_limit < 1):
        raise ValueError("per_source_delay_limit must be a positive integer")
    if per_pair_known_limit is not None and (
            type(per_pair_known_limit) is not int or per_pair_known_limit < 1):
        raise ValueError("per_pair_known_limit must be a positive integer")
    if per_pair_occurrence_limit is not None and (
            type(per_pair_occurrence_limit) is not int or per_pair_occurrence_limit < 1):
        raise ValueError("per_pair_occurrence_limit must be a positive integer")
    if per_pair_delay_limit is not None and (
            type(per_pair_delay_limit) is not int or per_pair_delay_limit < 1):
        raise ValueError("per_pair_delay_limit must be a positive integer")
    for name, bound in (("min_delay", min_delay), ("max_delay", max_delay)):
        if bound is not None and (type(bound) is not int or bound < 0):
            raise ValueError(f"{name} must be a nonnegative integer")
    if min_delay is not None and max_delay is not None and min_delay > max_delay:
        raise ValueError("min_delay must not exceed max_delay")
    for option, bounds in (("source_max_delay", source_max_delay),
                           ("source_min_delay", source_min_delay)):
        if bounds is None:
            continue
        if not isinstance(bounds, Mapping) or not bounds or any(
            not isinstance(name, str) or not name.strip() or type(bound) is not int or bound < 0
            for name, bound in bounds.items()
        ):
            raise ValueError(f"{option} must map nonblank sources to nonnegative integers")
    for option, bounds in (("pair_max_delay", pair_max_delay),
                           ("pair_min_delay", pair_min_delay)):
        if bounds is None:
            continue
        if not isinstance(bounds, Mapping) or not bounds or any(
            not isinstance(pair, tuple) or len(pair) != 2
            or not all(isinstance(part, str) and part.strip() for part in pair)
            or type(bound) is not int or bound < 0
            for pair, bound in bounds.items()
        ):
            raise ValueError(f"{option} must map nonblank (source, reference) pairs to nonnegative integers")
    if pair_delays is not None and (
        not isinstance(pair_delays, Mapping) or not pair_delays or any(
            not isinstance(pair, tuple) or len(pair) != 2
            or not all(isinstance(part, str) and part.strip() for part in pair)
            or not isinstance(seconds, (set, frozenset)) or not seconds
            or any(type(value) is not int or value < 0 for value in seconds)
            for pair, seconds in pair_delays.items()
        )
    ):
        raise ValueError("pair_delays must map nonblank (source, reference) pairs "
                         "to nonempty sets of nonnegative integers")
    allowed = grant.get("references")
    if not isinstance(allowed, (set, frozenset)):
        return {"status": "restricted"}
    legacy = all(isinstance(item, str) and item.strip() for item in allowed)
    if not legacy and not all(
        isinstance(item, tuple) and len(item) == 2
        and all(isinstance(part, str) and part.strip() for part in item)
        for item in allowed
    ):
        return {"status": "restricted"}
    if source is not None and (not isinstance(source, str) or reference is None):
        return {"status": "restricted"}
    if reference is not None and not isinstance(reference, str):
        return {"status": "restricted"}
    if source is not None and (source, reference) not in allowed:
        return {"status": "restricted"}
    if reference is not None and source is None and not any(
        reference == (item if legacy else item[1]) for item in allowed
    ):
        return {"status": "restricted"}
    if list_source is not None:
        if list_sources is not None or not isinstance(list_source, str):
            return {"status": "restricted"}
        list_sources = {list_source}
    if list_pairs is not None:
        if (source is not None or reference is not None or list_sources is not None
                or legacy or not isinstance(list_pairs, (set, frozenset))
                or not list_pairs or not list_pairs <= allowed or source_coverage is None):
            return {"status": "restricted"}
        list_sources = {pair[0] for pair in list_pairs}
        selected_refs = {pair[1] for pair in list_pairs}
    elif list_sources is not None:
        if (source is not None or reference is not None or legacy
                or not isinstance(list_sources, (set, frozenset)) or not list_sources
                or not all(isinstance(name, str) and name.strip() for name in list_sources)
                or source_coverage is None
                or not list_sources <= {pair[0] for pair in allowed}):
            return {"status": "restricted"}
    elif source is not None:
        list_sources = {source}
    if source_coverage is not None:
        if list_sources is None or not isinstance(source_coverage, Mapping):
            return {"status": "restricted"}
        for name in sorted(list_sources):
            if coverage != "complete":
                break
            coverage = source_coverage.get(name)
    if coverage != "complete":
        reason = coverage if coverage in ("delayed", "timeout") else "gap"
        return {"status": "partial", "reason": reason}
    results = []
    origins = {}
    ambiguous = False
    timestamps = {}
    conflict = False
    missing_asset = False
    for event in events:
        if event.get("scope") != scope:
            continue
        if _resource is not None:
            asset = event.get("resource")
            if _valid_asset(asset) and tuple(asset) != tuple(_resource):
                continue
        origin = event.get("origin")
        if not isinstance(origin, dict):
            return {"status": "partial", "reason": "invalid_origin"}
        original = origin.get("source")
        ref = origin.get("reference")
        if (list_sources is not None and isinstance(original, str)
                and original.strip() and original not in list_sources):
            continue
        if list_pairs is not None and isinstance(ref, str) and ref.strip():
            if ref not in selected_refs or (isinstance(original, str) and original.strip()
                                            and (original, ref) not in list_pairs):
                continue
        if (source is not None and reference is not None
                and isinstance(ref, str) and ref.strip() and ref != reference):
            continue
        occurred, known = origin.get("occurredAt"), origin.get("knownAt")
        if type(occurred) is not int or type(known) is not int or known < occurred:
            return {"status": "partial", "reason": "invalid_origin"}
        if known > known_at:
            continue
        if not start <= occurred < end:
            if _outside_window is not None:
                pair = (original, ref)
                if _valid_pair(pair) and pair in allowed:
                    _outside_window.setdefault(pair, set()).add((occurred, known))
            continue
        if known_since is not None and known <= known_since:
            continue
        if not all(isinstance(value, str) and value.strip() for value in (ref, original)):
            return {"status": "partial", "reason": "invalid_origin"}
        if reference is not None and ref != reference:
            continue
        if (ref if legacy else (original, ref)) not in allowed:
            return {"status": "restricted"}
        # Only an authorized event in the visible window can imply a gap.
        if _resource is not None and not _valid_asset(asset):
            missing_asset = True
            continue
        if legacy or (reference is not None and source is None):
            if origins.setdefault(ref, original) != original:
                ambiguous = True
        if deduplicate is True:
            key = (original, ref)
            if key in timestamps:
                conflict |= timestamps[key] != (occurred, known)
                continue
            timestamps[key] = (occurred, known)
        if source_occurred_from is not None and occurred < source_occurred_from.get(original, start):
            continue
        if source_occurred_until is not None and occurred >= source_occurred_until.get(original, end):
            continue
        if pair_occurred_from is not None and occurred < pair_occurred_from.get((original, ref), start):
            continue
        if pair_occurred_until is not None and occurred >= pair_occurred_until.get((original, ref), end):
            continue
        if pair_occurred_times is not None:
            times = pair_occurred_times.get((original, ref))
            if times is not None and occurred not in times:
                continue
        if (source_known_since is not None and original in source_known_since
                and known < source_known_since[original]):
            continue
        if (source_known_until is not None and original in source_known_until
                and known > source_known_until[original]):
            continue
        if pair_known_since is not None and known < pair_known_since.get((original, ref), known):
            continue
        if pair_known_until is not None and known > pair_known_until.get((original, ref), known):
            continue
        if pair_known_times is not None:
            times = pair_known_times.get((original, ref))
            if times is not None and known not in times:
                continue
        elapsed = known - occurred
        if min_delay is not None and elapsed < min_delay:
            continue
        if max_delay is not None and elapsed > max_delay:
            continue
        if (source_min_delay is not None and original in source_min_delay
                and elapsed < source_min_delay[original]):
            continue
        if (source_max_delay is not None and original in source_max_delay
                and elapsed > source_max_delay[original]):
            continue
        if pair_min_delay is not None and elapsed < pair_min_delay.get((original, ref), elapsed):
            continue
        if pair_max_delay is not None and elapsed > pair_max_delay.get((original, ref), elapsed):
            continue
        if pair_delays is not None:
            seconds = pair_delays.get((original, ref))
            if seconds is not None and elapsed not in seconds:
                continue
        results.append({"source": original, "reference": ref,
                        "occurredAt": occurred, "knownAt": known})
    if missing_asset:
        return {"status": "partial", "reason": "missing_asset"}
    if ambiguous:
        return {"status": "partial", "reason": "ambiguous_source"}
    if conflict:
        return {"status": "partial", "reason": "replica_conflict"}
    direction = -1 if latest_first else 1
    other_time = "knownAt" if order_by == "occurredAt" else "occurredAt"

    def delay(row):
        return row["knownAt"] - row["occurredAt"]

    def sort_key(row):
        primary = delay(row) if order_by == "delay" else row[order_by]
        return direction * primary, row["reference"], row["source"], row[other_time]

    if order_by in ("source", "referenceThenTime"):
        # Stable sorting keeps ties chronological in either direction.
        primary, other = ("source", "reference") if order_by == "source" else ("reference", "source")
        results.sort(key=lambda row: (row["occurredAt"], row[other], row["knownAt"]))
        results.sort(key=lambda row: row[primary], reverse=latest_first)
    else:
        results.sort(key=sort_key)
    status = "complete"
    for cap, group_by in ((per_pair_limit, itemgetter("source", "reference")),
                          (pair_limits, itemgetter("source", "reference")),
                          (per_reference_limit, itemgetter("reference")),
                          (per_source_limit, itemgetter("source")),
                          (source_limits, itemgetter("source")),
                          (per_occurrence_limit, itemgetter("occurredAt")),
                          (per_known_limit, itemgetter("knownAt")),
                          (per_delay_limit, delay),
                          (per_source_occurrence_limit, itemgetter("source", "occurredAt")),
                          (per_source_known_limit, itemgetter("source", "knownAt")),
                          (per_source_delay_limit, lambda row: (row["source"], delay(row))),
                          (per_pair_known_limit, itemgetter("source", "reference", "knownAt")),
                          (per_pair_occurrence_limit, itemgetter("source", "reference", "occurredAt")),
                          (per_pair_delay_limit, lambda row: (
                              row["source"], row["reference"], delay(row)))):
        if cap is None:
            continue
        by_group = isinstance(cap, Mapping)
        counts = {}
        kept = []
        for row in results:
            group = group_by(row)
            count = counts.get(group, 0)
            group_limit = cap.get(group) if by_group else cap
            if group_limit is not None and count >= group_limit:
                status = "truncated"
                continue
            counts[group] = count + 1
            kept.append(row)
        results = kept
    if limit is not None and len(results) > limit:
        results = results[:limit]
        status = "truncated"
    if fields != _EVENT_FIELDS:
        results = [{key: value for key, value in row.items() if key in fields}
                   for row in results]
    return {"status": status, "events": results, "count": len(results)}


def query_event_correction_review(events, corrections, permissions, scope, start, end,
                                  previous_known_at, known_at, *, correction_permissions,
                                  correction_authority, coverage="unknown",
                                  correction_coverage="unknown"):
    """Compare security-event records at two knowledge cutoffs using current grants.

    The occurrence window [start, end) selects returned originals. A currently
    readable original elsewhere in the same scope can corroborate a conflicting
    target for a correction, without appearing in the response. Corrections use
    the same scope and origin shape, plus a `corrects` (original source, reference)
    tuple and an explicit `publisher` matching the correction's origin source.
    Their occurredAt is issuance time and knownAt is when the correction became
    known. Issuance falls between original occurrence and correction knowledge.
    Each cutoff uses only the original timestamps and correction claims known
    by that cutoff. An undated claim can make the current review unconfirmed.
    The two feeds may be one-shot iterables.

    Both read grants use the scoped query_security_events format with all four
    origin fields and source/reference pairs. The independent authority map is
    keyed by (scope, original source) with sets of (publisher, original reference).
    All policy inputs are trusted current snapshots. Coverage describes the
    feeds through known_at. For complete coverage, supply the correction history
    and its readable target originals, including targets outside the occurrence
    window. A correction whose scope cannot be established can make its target
    unconfirmed at the applicable cutoffs, even with complete feed coverage.
    The response reports correction_scope_unknown for current uncertainty.
    This requires readable correction and original references and publisher
    authority for the original in the requested scope. The uncertain correction
    is never returned as a record. A known mismatch in any position of a
    three-part scope tuple leaves the requested scope unaffected.
    Supply incomplete coverage when the feed cannot identify relevant records.

    Each event includes its original and previous/current record status. Review
    lists previously known original keys whose verified corrections or conflict
    status changed. A correction conflict shows its candidates. Partial results
    preserve readable evidence and report what could not be verified.
    Disagreeing in-window replicas make that key unconfirmed at the cutoffs
    where the disagreement was known, with a replica_conflict reason. The original
    keeps the unique in-window timestamps from the previous cutoff, or the current
    cutoff for a newly known key. If those timestamps disagree, the original contains
    only source and reference.
    """
    if (not isinstance(scope, Scope) or not all(
            isinstance(part, str) and part.strip() for part in scope)
            or not isinstance(permissions, Mapping)):
        return {"status": "restricted"}
    try:
        grant = permissions.get(scope)
        if (not isinstance(grant, Mapping) or grant.get("fields", _EVENT_FIELDS) != _EVENT_FIELDS
                or not isinstance(grant.get("references"), (set, frozenset))
                or not all(map(_valid_pair, grant["references"]))):
            return {"status": "restricted"}
        if (type(previous_known_at) is not int or type(known_at) is not int
                or previous_known_at > known_at):
            raise ValueError("previous_known_at must be an integer no later than known_at")
        original_times = {}
        # Keep the replicas so the review can resolve each cutoff independently.
        original = query_security_events(events if events is not None else (), {scope: grant},
                                         scope, start, end, known_at,
                                         coverage=coverage if events is not None else "unknown",
                                         _outside_window=original_times)
    except OSError:
        return {"status": "partial", "reason": "event_read_unavailable"}
    if original["status"] != "complete":
        return original
    return _review_corrections(original["events"], original_times, corrections, scope,
                               previous_known_at, known_at, correction_permissions, correction_authority,
                               correction_coverage, _EVENT_FIELDS)


def query_event_timeline(impact, events, permissions, scope, resource, deployment,
                         deployed_at, start, end, known_at, *, coverage="unknown"):
    """Compare synthetic occurrences and arrivals to an explicit UTC deployment.

    Pass a validated asset impact snapshot at deployment time and trusted grants.
    Coverage describes the selected asset and service over [start, end).
    Matching the deployment context does not establish causality.
    """
    if impact.get("status") == "restricted":
        return {"status": "restricted"}
    if impact.get("status") != "candidates":
        return {"status": "mapping_unknown"}
    if not isinstance(scope, Scope) or not all(
            isinstance(part, str) and part.strip() for part in scope):
        return {"status": "restricted"}
    grant = permissions.get(scope, {})
    if (grant.get("original") is not True or grant.get("current") is not True
            or grant.get("fields", _EVENT_FIELDS) != _EVENT_FIELDS):
        return {"status": "restricted"}
    if (type(deployed_at) is not int or type(known_at) is not int
            or type(start) is not int or type(end) is not int
            or not start <= deployed_at < end or deployed_at > known_at):
        raise ValueError("deployment must be known and within the occurrence window")

    def supported(link):
        return (isinstance(link, Mapping) and isinstance(link.get("source"), str)
                and link["source"].strip()
                and all(type(link.get(k)) is int for k in ("validFrom", "validUntil", "collectedAt"))
                and link["validFrom"] <= deployed_at < link["validUntil"]
                and link["collectedAt"] <= impact["knownAt"])

    if (not _valid_asset(resource) or not _valid_asset(impact.get("resource"))
            or tuple(resource) != tuple(impact["resource"])
            or (impact.get("organization"), impact.get("environment")) != scope[:2]
            or type(impact.get("validAt")) is not int or impact["validAt"] != deployed_at
            or type(impact.get("knownAt")) is not int or impact["knownAt"] > known_at
            or not isinstance(deployment, str) or not deployment.strip()
            or not any(row.get("service") == scope.service and row.get("deployment") == deployment
                       and any(map(supported, row.get("evidence") or []))
                       for row in impact.get("candidates") or [] if isinstance(row, Mapping))):
        return {"status": "mapping_unknown"}

    result = query_security_events(events, permissions, scope, start, end, known_at,
                                   coverage=coverage, deduplicate=True, limit=50,
                                   _resource=resource)
    if "events" not in result:
        return result

    def phase(timestamp):
        return "before" if timestamp < deployed_at else "at" if timestamp == deployed_at else "after"

    for row in result["events"]:
        row.update(occurredPhase=phase(row["occurredAt"]), knownPhase=phase(row["knownAt"]),
                   delaySeconds=row["knownAt"] - row["occurredAt"])
    return dict(result, organization=scope.organization, environment=scope.environment,
                service=scope.service, resource=list(resource), deployment=deployment,
                deployedAt=deployed_at, start=start, end=end, knownAt=known_at)
