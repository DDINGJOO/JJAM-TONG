"""Resolve authorized correction claims for local security-event review."""

from collections import defaultdict
from collections.abc import Mapping


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_pair(value):
    return isinstance(value, tuple) and len(value) == 2 and all(map(_nonblank, value))


def _readable_corrections(permissions, scope, fields):
    if not isinstance(permissions, Mapping):
        return None
    grant = permissions.get(scope, {})
    if not isinstance(grant, Mapping):
        return None
    if (any(grant.get(flag) is not True for flag in ("original", "current", "mapped"))
            or grant.get("fields", fields) != fields):
        return frozenset()
    allowed = grant.get("references")
    if not isinstance(allowed, (set, frozenset)) or not all(map(_valid_pair, allowed)):
        return None
    return allowed


def _read_candidates(corrections, scope, cutoff, original_times, allowed, authority, candidates):
    for row in corrections:
        if not isinstance(row, Mapping):
            continue
        row_scope = row.get("scope")
        scoped = isinstance(row_scope, tuple) and row_scope == scope
        if (not scoped and isinstance(row_scope, tuple) and len(row_scope) == len(scope)
                and any(_nonblank(part) and part != expected
                        for part, expected in zip(row_scope, scope))):
            continue

        target, origin = row.get("corrects"), row.get("origin")
        if not _valid_pair(target) or target not in original_times or not isinstance(origin, Mapping):
            continue
        source, reference = origin.get("source"), origin.get("reference")
        if not _valid_pair((source, reference)) or (source, reference) not in allowed:
            continue
        known = origin.get("knownAt")
        if type(known) is int and known > cutoff:
            continue
        publisher = row.get("publisher")
        if _nonblank(publisher) and publisher != source:
            continue
        try:
            grants = authority.get((scope, target[0]), frozenset())
        except OSError:
            grants = None
        if not isinstance(grants, (set, frozenset)):
            reason = "correction_authority_unavailable"
        elif (source, target[1]) not in grants:
            continue
        elif not scoped:
            reason = "correction_scope_unknown"
        elif not _nonblank(publisher):
            reason = "unconfirmed_correction"
        else:
            reason = None
        issued = origin.get("occurredAt")
        record = (source, reference, issued if type(issued) is int else None,
                  known if type(known) is int else None)
        candidates[target].add((record, reason))


def _claims_at(original_times, candidates, cutoff, *, include_undated):
    visible = defaultdict(list)
    targets = defaultdict(set)
    pending = defaultdict(set)
    for target, notices in candidates.items():
        times = [(occurred, known) for occurred, known in original_times[target] if known <= cutoff]
        if not times:
            continue
        original_occurred = times[0][0] if len(times) == 1 else None
        for record, reason in notices:
            _, _, issued, known = record
            if known is None:
                if not include_undated:
                    continue
            elif known > cutoff:
                continue
            notice = record[:2]
            if (reason is None and original_occurred is not None and issued is not None
                    and known is not None and original_occurred <= issued <= known):
                visible[target].append(record)
                targets[notice].add(target)
            else:
                pending[target].add((notice, reason or "unconfirmed_correction"))
    claims = {target: (sorted(records), len(records) > 1 or any(
        len(targets[record[:2]]) > 1 for record in records))
        for target, records in visible.items()}
    return claims, pending


def _snapshot(records, conflict, unconfirmed):
    if conflict:
        status = "conflict"
    elif unconfirmed:
        status = "unconfirmed"
    elif records:
        status = "corrected"
    else:
        status = "original"
    result = {"status": status}
    if records:
        fields = ("source", "reference", "occurredAt", "knownAt")
        result["corrections"] = [dict(zip(fields, record)) for record in records]
    return result


def _review_corrections(events, original_times, corrections, scope, previous, current, permissions,
                        authority, coverage, fields):
    window_times = defaultdict(set)
    for row in events:
        key = (row["source"], row["reference"])
        times = (row["occurredAt"], row["knownAt"])
        window_times[key].add(times)
        original_times.setdefault(key, set()).add(times)
    candidates = defaultdict(set)
    reasons = set()
    allowed = frozenset()
    if window_times:
        try:
            allowed = _readable_corrections(permissions, scope, fields)
        except OSError:
            allowed = None
        if allowed is None:
            reasons.add("correction_access_unavailable")
        elif allowed:
            if not isinstance(authority, Mapping):
                reasons.add("correction_authority_unavailable")
            elif coverage != "complete" or corrections is None:
                detail = coverage if coverage in ("delayed", "timeout") else "gap"
                reasons.add(f"correction_coverage_{detail}")

    incomplete = bool(reasons)
    if allowed and not incomplete:
        try:
            _read_candidates(corrections, scope, current, original_times, allowed, authority,
                             candidates)
        except OSError:
            incomplete = True
            reasons.add("correction_read_unavailable")

    previous_claims, previous_pending = _claims_at(
        original_times, candidates, previous, include_undated=False)
    current_claims, current_pending = _claims_at(
        original_times, candidates, current, include_undated=True)
    outside_issues = defaultdict(set)
    for key, issues in current_pending.items():
        for notice, reason in issues:
            if key in window_times:
                reasons.add(reason)
            else:
                outside_issues[notice].add(reason)
    review = []
    rows = []
    for key, times in window_times.items():
        earlier_times = {(occurred, known) for occurred, known in times if known <= previous}
        original = {"source": key[0], "reference": key[1]}
        record_times = earlier_times or times
        if len(record_times) == 1:
            occurred, known = next(iter(record_times))
            original.update(occurredAt=occurred, knownAt=known)
        replica_conflict = len(times) > 1
        if replica_conflict:
            reasons.add("replica_conflict")
        then = previous_claims.get(key, ([], False))
        now = current_claims.get(key, ([], False))
        if now[1]:
            reasons.add("correction_conflict")
        # An unresolved outside target matters only for a notice used in the response.
        for record in now[0]:
            reasons.update(outside_issues.get(record[:2], ()))
        if not earlier_times:
            earlier = {"status": "not_known"}
        else:
            earlier = _snapshot(*then, incomplete or len(earlier_times) > 1 or key in previous_pending)
            if now != then:
                review.append({"source": key[0], "reference": key[1]})
        rows.append({"original": original, "previous": earlier,
                     "current": _snapshot(*now, incomplete or replica_conflict or key in current_pending)})

    result = {"status": "partial" if reasons else "complete", "events": rows, "review": review,
              "previousKnownAt": previous, "knownAt": current}
    if reasons:
        result["reasons"] = sorted(reasons)
    return result
