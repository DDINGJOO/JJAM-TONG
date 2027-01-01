"""Read opaque evidence references for one synthetic build and event tick."""

from collections.abc import Mapping
from heapq import heappush, heappushpop
from typing import NamedTuple


_KNOWN_KINDS = frozenset({"observed", "candidate", "hypothesis"})
_CONFIRMING_KINDS = frozenset({"observed", "candidate"})


class Scope(NamedTuple):
    organization: str
    environment: str
    service: str
    build: str
    tick: int


def _valid_scope(scope):
    return (isinstance(scope, Scope) and type(scope.tick) is int
            and all(isinstance(part, str) and part.strip() for part in scope[:-1]))


def _known_kind(kind):
    return isinstance(kind, str) and kind in _KNOWN_KINDS


def _validate_expected_kind(kind):
    if kind is not None and not _known_kind(kind):
        raise ValueError("Expected observed, candidate or hypothesis")


def _string_set(values, field):
    if (not isinstance(values, (set, frozenset)) or not values
            or not all(isinstance(value, str) and value.strip() for value in values)):
        raise ValueError(f"Expected a nonempty set of nonblank {field} strings")
    return frozenset(values)


def _collection_ticks(values):
    if (not isinstance(values, (set, frozenset)) or not values
            or not all(type(value) is int for value in values)):
        raise ValueError("Expected a nonempty set of integer collection ticks")
    return frozenset(values)


def _string_collection_set(pairs, field):
    if not isinstance(pairs, (set, frozenset)) or not pairs:
        raise ValueError(f"Expected a nonempty set of ({field}, collection tick) pairs")
    for pair in pairs:
        if (not isinstance(pair, tuple) or len(pair) != 2
                or not isinstance(pair[0], str) or not pair[0].strip() or type(pair[1]) is not int):
            raise ValueError(f"Expected a nonblank {field} and an integer collection tick in each tuple")
    return frozenset(pairs)


def _ref_collection_set(pairs):
    return _string_collection_set(pairs, "reference")


def _kind_collection_set(pairs):
    if not isinstance(pairs, (set, frozenset)) or not pairs:
        raise ValueError("Expected a nonempty set of (kind, collection tick) pairs")
    for pair in pairs:
        if (not isinstance(pair, tuple) or len(pair) != 2
                or not _known_kind(pair[0]) or type(pair[1]) is not int):
            raise ValueError("Expected a known kind and an integer collection tick in each tuple")
    return frozenset(pairs)


def _kind_set(values):
    kinds = _string_set(values, "kind")
    if not all(_known_kind(kind) for kind in kinds):
        raise ValueError("Expected observed, candidate or hypothesis")
    return kinds


def _kind_pair_set(pairs, field):
    if not isinstance(pairs, (set, frozenset)) or not pairs:
        raise ValueError(f"Expected a nonempty set of (kind, {field}) pairs")
    for pair in pairs:
        if (not isinstance(pair, tuple) or len(pair) != 2 or not _known_kind(pair[0])
                or not isinstance(pair[1], str) or not pair[1].strip()):
            raise ValueError(f"Expected a known kind and a nonblank {field} in each tuple")
    return frozenset(pairs)


def _kind_version_ref_set(triples):
    if not isinstance(triples, (set, frozenset)) or not triples:
        raise ValueError("Expected a nonempty set of (kind, version, reference) triples")
    for triple in triples:
        if (not isinstance(triple, tuple) or len(triple) != 3 or not _known_kind(triple[0])
                or not all(isinstance(part, str) and part.strip() for part in triple[1:])):
            raise ValueError("Expected a known kind, nonblank version and reference in each tuple")
    return frozenset(triples)


def _version_ref_collection_set(triples):
    if not isinstance(triples, (set, frozenset)) or not triples:
        raise ValueError("Expected a nonempty set of (version, reference, collection tick) triples")
    for triple in triples:
        if (not isinstance(triple, tuple) or len(triple) != 3 or type(triple[2]) is not int
                or not all(isinstance(part, str) and part.strip() for part in triple[:2])):
            raise ValueError("Expected a nonblank version, reference and integer collection tick")
    return frozenset(triples)


def _version_ref_set(pairs):
    if not isinstance(pairs, (set, frozenset)) or not pairs:
        raise ValueError("Expected a nonempty set of (version, reference) pairs")
    for pair in pairs:
        if (not isinstance(pair, tuple) or len(pair) != 2
                or not all(isinstance(part, str) and part.strip() for part in pair)):
            raise ValueError("Expected a (version, reference) tuple of nonblank strings")
    return frozenset(pairs)


def _versions_by_ref(pairs):
    versions = {}
    for version, ref in _version_ref_set(pairs):
        versions.setdefault(ref, set()).add(version)
    return versions


def _validate_freshness_filters(fresh_only, stale_only):
    if type(stale_only) is not bool:
        raise ValueError("Expected a boolean stale_only flag")
    if fresh_only is True and stale_only:
        raise ValueError("Cannot combine fresh_only and stale_only")


def _validate_window(as_of, max_age, required):
    if required or as_of is not None or max_age is not None:
        if type(as_of) is not int or type(max_age) is not int or max_age < 0:
            raise ValueError("Expected an integer as_of and a nonnegative integer max_age")


def _validate_since(collected_since, as_of):
    if collected_since is not None and (
            type(collected_since) is not int or type(as_of) is not int or collected_since > as_of):
        raise ValueError("Expected integer collected_since at or before integer as_of")


def query_agent_evidence(rows, permissions, scope, *, coverage="unknown", limit=10,
                         as_of=None, max_age=None, include_kind=False, expected_version=None,
                         expected_versions=None, expected_kind=None, expected_ref=None,
                         expected_refs=None, expected_source=None, expected_version_refs=None,
                         fresh_only=False, stale_only=False, newest_first=False, collected_since=None,
                         expected_kinds=None, expected_kind_refs=None, expected_kind_versions=None,
                         expected_kind_version_refs=None, expected_collection_ticks=None,
                         expected_ref_collections=None, expected_kind_collections=None,
                         expected_version_collections=None,
                         expected_version_ref_collections=None, known_at=None):
    """The caller supplies current read grants and collection coverage for this point.

    Each grant covers all projected references at that exact point. The limit
    bounds returned records, not the scan. Preserve input order by default.
    With newest_first=True, exclude undated records and select by descending
    collection tick, retaining input order for ties. Report gaps across the scan.

    Supply both as_of and max_age in collection ticks to label freshness.
    Keep stale and undated references with gaps by default. With fresh_only=True,
    require both ticks and keep only fresh references while preserving gaps.
    With stale_only=True, keep only dated references older than max_age.
    The two filters are mutually exclusive and require the same window.
    Exclude future collections. With collected_since, require the freshness
    window and return only dated records in (collected_since, as_of].
    With known_at, require the freshness window and a separate inclusive
    acquisition cutoff. Hide rows past either cutoff before reporting gaps.
    Skip rows with a known kind outside the kind selectors before checking
    for missing fields. Report time gaps after applying the query's selectors.
    Require collection at or before knownAt, and observations at or after scope.tick.
    Static snapshots may predate scope.tick. Project knownAt.
    expected_collection_ticks selects exact integer ticks from a nonempty
    set or frozenset. Undated rows still report freshness-unknown.
    Intersect with exact (reference, collection tick) pairs in expected_ref_collections.
    Intersect with exact (kind, collection tick) pairs in expected_kind_collections.
    Intersect with exact (version, collection tick) pairs in expected_version_collections.
    Match exact (version, reference, collection tick) triples in expected_version_ref_collections.
    Opt in to explicit evidence kinds. Never infer a kind from the source.
    Intersect expected_kind and expected_kinds independently of kind projection.
    Match exact (kind, reference) pairs in expected_kind_refs before limiting.
    Intersect with exact (kind, version) pairs in expected_kind_versions.
    Match all three fields together in expected_kind_version_refs.
    Skip other named sources before evaluating gaps. Keep unattributable rows partial.
    Match supplied original references and versions exactly before counting records.
    A nonempty set or frozenset of expected_refs intersects with expected_ref.
    The same rule applies to expected_versions and expected_version.
    Intersect these filters with a nonempty set of (version, reference) tuples
    in expected_version_refs. Skip unselected references and report mismatches
    when a selected reference has a version outside its allowed set.
    All selected references share one limit and ordering.
    """
    if not _valid_scope(scope) or permissions.get(scope) is not True:
        return {"status": "authorization-restricted", "records": []}
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive record limit")
    _validate_expected_kind(expected_kind)
    if expected_kinds is not None:
        expected_kinds = _kind_set(expected_kinds)
    if expected_kind_collections is not None:
        expected_kind_collections = _kind_collection_set(expected_kind_collections)
    if expected_source is not None and (
            not isinstance(expected_source, str) or not expected_source.strip()):
        raise ValueError("Expected a nonblank source string")
    if expected_ref is not None and (
            not isinstance(expected_ref, str) or not expected_ref.strip()):
        raise ValueError("Expected a nonblank reference string")
    if expected_refs is not None:
        expected_refs = _string_set(expected_refs, "reference")
    if expected_ref_collections is not None:
        expected_ref_collections = _ref_collection_set(expected_ref_collections)
        selected_refs = {ref for ref, _ in expected_ref_collections}
        expected_refs = selected_refs if expected_refs is None else expected_refs & selected_refs
    if expected_kind_refs is not None:
        expected_kind_refs = _kind_pair_set(expected_kind_refs, "reference")
        selected_refs = {ref for _, ref in expected_kind_refs}
        expected_refs = selected_refs if expected_refs is None else expected_refs & selected_refs
    if expected_kind_versions is not None:
        expected_kind_versions = _kind_pair_set(expected_kind_versions, "version")
    if expected_kind_version_refs is not None:
        expected_kind_version_refs = _kind_version_ref_set(expected_kind_version_refs)
        selected_refs = {ref for _, _, ref in expected_kind_version_refs}
        expected_refs = selected_refs if expected_refs is None else expected_refs & selected_refs
    if expected_versions is not None:
        expected_versions = _string_set(expected_versions, "version")
    if expected_version_collections is not None:
        expected_version_collections = _string_collection_set(expected_version_collections, "version")
    if expected_version_ref_collections is not None:
        expected_version_ref_collections = _version_ref_collection_set(expected_version_ref_collections)
        selected_refs = {ref for _, ref, _ in expected_version_ref_collections}
        expected_refs = selected_refs if expected_refs is None else expected_refs & selected_refs
    versions_by_ref = (_versions_by_ref(expected_version_refs)
                       if expected_version_refs is not None else None)
    if expected_version is not None and (
            not isinstance(expected_version, str) or not expected_version.strip()):
        raise ValueError("Expected a nonblank version string")
    _validate_freshness_filters(fresh_only, stale_only)
    _validate_window(as_of, max_age, fresh_only is True or stale_only or known_at is not None)
    if known_at is not None and type(known_at) is not int:
        raise ValueError("Expected an integer known_at")
    _validate_since(collected_since, as_of)
    if expected_collection_ticks is not None:
        expected_collection_ticks = _collection_ticks(expected_collection_ticks)
    if known_at is not None:
        snapshot_kinds = _KNOWN_KINDS if expected_kinds is None else expected_kinds
        if expected_kind is not None:
            snapshot_kinds &= {expected_kind}
        for selector in (expected_kind_refs, expected_kind_versions,
                         expected_kind_version_refs, expected_kind_collections):
            if selector is not None:
                snapshot_kinds &= {entry[0] for entry in selector}

    if coverage not in ("complete", "partial", "missing", "expired"):
        coverage = "unknown"
    gaps = set() if coverage == "complete" else {coverage}
    records = []
    newest = []
    truncated = False
    for position, row in enumerate(rows):
        if not _valid_scope(row.get("scope")) or row["scope"] != scope:
            continue
        if expected_source is not None:
            source = row.get("source")
            if isinstance(source, str) and source.strip() and source != expected_source:
                continue
        collected = row.get("collectedAt")
        if known_at is not None:
            learned = row.get("knownAt")
            if ((type(collected) is int and collected > as_of)
                    or (type(learned) is int and learned > known_at)):
                continue
            kind = row.get("kind")
            if _known_kind(kind) and kind not in snapshot_kinds:
                continue
        if collected_since is not None and type(collected) is int and collected <= collected_since:
            continue
        if as_of is not None and type(collected) is int and collected > as_of:
            gaps.add("not-yet-collected")
            continue
        origin = {key: row.get(key) for key in ("source", "originalRef", "version")}
        if not all(isinstance(value, str) and value.strip() for value in origin.values()):
            gaps.add("missing-origin")
            continue
        ref, version = origin["originalRef"], origin["version"]
        if expected_ref is not None and ref != expected_ref:
            continue
        if expected_refs is not None and ref not in expected_refs:
            continue
        if versions_by_ref is not None and ref not in versions_by_ref:
            continue
        if ((versions_by_ref is not None and version not in versions_by_ref[ref])
                or (expected_version is not None and version != expected_version)
                or (expected_versions is not None and version not in expected_versions)):
            gaps.add("version-mismatch")
            continue
        if (include_kind is True or expected_kind is not None or expected_kinds is not None
                or expected_kind_refs is not None or expected_kind_versions is not None
                or expected_kind_version_refs is not None or expected_kind_collections is not None):
            kind = row.get("kind")
            if not _known_kind(kind):
                kind = "unknown"
                gaps.add("kind-unknown")
            if expected_kind is not None and kind != expected_kind:
                continue
            if expected_kinds is not None and kind not in expected_kinds:
                continue
            if expected_kind_refs is not None and (kind, ref) not in expected_kind_refs:
                continue
            if expected_kind_versions is not None and (kind, version) not in expected_kind_versions:
                continue
            if (expected_kind_version_refs is not None
                    and (kind, version, ref) not in expected_kind_version_refs):
                continue
            if include_kind is True:
                origin["kind"] = kind
        if type(collected) is int and (
                (expected_collection_ticks is not None
                 and collected not in expected_collection_ticks)
                or (expected_ref_collections is not None
                    and (ref, collected) not in expected_ref_collections)
                or (expected_kind_collections is not None
                    and (kind, collected) not in expected_kind_collections)
                or (expected_version_collections is not None
                    and (version, collected) not in expected_version_collections)
                or (expected_version_ref_collections is not None
                    and (version, ref, collected) not in expected_version_ref_collections)):
            continue
        if known_at is not None and type(learned) is not int:
            gaps.add("knowledge-time-unknown")
            continue
        if type(collected) is not int:
            gaps.add("freshness-unknown")
            if (known_at is not None or newest_first is True or collected_since is not None
                    or expected_collection_ticks is not None or expected_ref_collections is not None
                    or expected_kind_collections is not None or expected_version_collections is not None
                    or expected_version_ref_collections is not None):
                continue
            collected = None
        elif known_at is not None:
            if collected > learned:
                gaps.add("collection-after-acquisition")
                continue
            if row.get("kind") == "observed" and collected < scope.tick:
                gaps.add("observation-before-event")
                continue
        if as_of is not None:
            if collected is None:
                origin["freshness"] = "unknown"
            elif as_of - collected > max_age:
                origin["freshness"] = "stale"
                gaps.add("stale")
            else:
                origin["freshness"] = "fresh"
            if stale_only and origin["freshness"] != "stale":
                continue
            if fresh_only is True and origin["freshness"] != "fresh":
                continue
        if known_at is not None:
            origin["knownAt"] = learned
        if newest_first is True:
            entry = (collected, -position, dict(origin, collectedAt=collected))
            if len(newest) == limit:
                truncated = True
                heappushpop(newest, entry)
            else:
                heappush(newest, entry)
            continue
        if len(records) == limit:
            truncated = True
            continue
        records.append(dict(origin, collectedAt=collected))

    if newest:
        records = [entry[2] for entry in sorted(newest, reverse=True)]
    status = "complete" if records else "no-data"
    if gaps:
        status = "partial"
    if truncated:
        status = "truncated"
    return {"scope": scope, "status": status, "coverage": coverage,
            "gaps": sorted(gaps), "records": records, "limit": limit}


def query_agent_sources(rows, permissions, scope, *, source_coverage, limit=10,
                        as_of=None, max_age=None, include_kind=False, source_grants=None,
                        source_max_age=None, source_limits=None, source_versions=None,
                        source_version_sets=None, expected_kind=None, source_kinds=None, source_refs=None,
                        source_ref_sets=None, source_version_refs=None,
                        fresh_only=False, stale_only=False, newest_first=False, collected_since=None,
                        source_collected_since=None, source_fresh_only=None, source_stale_only=None,
                        source_newest_first=None, source_as_of=None, source_include_kind=None,
                        source_kind_sets=None, source_kind_refs=None, source_kind_versions=None,
                        source_kind_version_refs=None, source_excluded_version_refs=None,
                        source_excluded_kind_version_refs=None, source_excluded_kind_refs=None,
                        source_excluded_kind_versions=None, source_collection_ticks=None,
                        source_ref_collections=None, source_kind_collections=None,
                        source_version_collections=None,
                        source_version_ref_collections=None):
    """Read 1–16 requested sources with a separate record limit for each.

    The mapping keys identify requested sources. Use unknown for absent coverage.
    If supplied, source_grants maps source names to current grants for this scope.
    Require explicit True in addition to the scope grant.
    If supplied, source_limits must give a positive integer for each authorized
    source. Each source returns at most the smaller of its value and limit.
    If supplied, source_versions gives an exact nonblank original version
    for every authorized source. Only matches count toward its limit.
    source_version_sets accepts a nonempty set or frozenset of original
    versions per authorized source, intersected with source_versions.
    If supplied, source_refs gives an exact nonblank original reference
    for every authorized source. Match it before version checks and limits.
    If supplied, source_ref_sets gives a nonempty set or frozenset of original
    references per authorized source, intersected with source_refs.
    source_version_refs intersects these filters with a nonempty set or
    frozenset of (version, reference) tuples for each authorized source.
    source_excluded_version_refs skips exact (version, reference) pairs
    before selection and limits. Supply a nonempty set or frozenset per
    listed source. Unlisted sources have no exclusions.
    source_excluded_kind_version_refs likewise skips exact (kind, version,
    reference) triples for each listed source, independently of include_kind.
    source_excluded_kind_refs skips exact (kind, reference) pairs across
    versions for each listed source. source_excluded_kind_versions skips
    exact (kind, version) pairs across references for each listed source.
    Incomplete origins still report gaps.
    Before applying limits, filter by a shared expected_kind or supply
    source_kinds with one known kind for every authorized source.
    source_kind_sets intersects either filter with a nonempty set or
    frozenset of known kinds for each authorized source.
    source_kind_refs further restricts each authorized source to a nonempty
    set or frozenset of exact (kind, reference) tuples.
    source_kind_versions likewise selects exact (kind, version) tuples
    per authorized source before ordering and limiting.
    source_kind_version_refs intersects these filters with a nonempty set
    or frozenset of (kind, version, reference) tuples per authorized source.
    Use source_include_kind to add kind output for selected sources.
    False or omitted flags preserve the shared include_kind setting.
    With as_of, use either a shared max_age or a source_max_age mapping
    giving an inclusive tick limit for every authorized source.
    With source_as_of, use the earlier of each listed tick and the required
    shared as_of for both visibility and freshness. Other sources use as_of.
    Both collected_since and source_collected_since are exclusive lower bounds.
    Use the later tick when both apply. Unlisted sources use only the shared bound.
    source_collection_ticks intersects the window with a nonempty set or
    frozenset of exact integer ticks per authorized source before ordering
    and limiting. It also works without a freshness window.
    source_ref_collections intersects these filters with a nonempty set or
    frozenset of exact (reference, collection tick) pairs per authorized source.
    source_kind_collections likewise selects exact (kind, collection tick)
    pairs per authorized source without requiring kind in the output.
    source_version_collections intersects these filters with a nonempty set
    or frozenset of exact (version, collection tick) pairs per authorized source.
    source_version_ref_collections likewise selects exact (version, reference,
    collection tick) triples per authorized source.
    With fresh_only=True, require that window and exclude stale and undated
    records before each source limit while retaining their gaps.
    A source_fresh_only mapping can enable this filter for selected sources.
    False or omitted entries retain the shared fresh_only setting.
    With stale_only=True, select only dated references older than each
    source's threshold. source_stale_only can enable this per source.
    False or omitted entries retain the shared stale_only setting.
    An authorized source cannot require both fresh and stale references.
    With newest_first=True, select the latest dated records independently
    per source, keeping input order for ties and reporting undated gaps.
    A source_newest_first mapping can enable this ordering for selected
    sources. False or omitted entries retain the shared newest_first setting.
    An unattributable row at this point prevents confirming any source empty.
    """
    if not _valid_scope(scope) or permissions.get(scope) is not True:
        return {"status": "authorization-restricted", "records": []}
    if (not isinstance(source_coverage, Mapping) or not 1 <= len(source_coverage) <= 16
            or not all(isinstance(key, str) and key.strip() for key in source_coverage)):
        raise ValueError("Expected coverage for 1 to 16 named sources")

    grouped = {key: [] for key in source_coverage
               if source_grants is None or (isinstance(source_grants, Mapping)
                                            and source_grants.get(key) is True)}
    if not grouped:
        return {"status": "authorization-restricted", "records": []}
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive record limit")
    _validate_expected_kind(expected_kind)
    kinds = dict.fromkeys(grouped, expected_kind)
    if source_kinds is not None:
        if expected_kind is not None or not isinstance(source_kinds, Mapping):
            raise ValueError("Expected a source_kinds mapping without expected_kind")
        for key in grouped:
            kind = source_kinds.get(key)
            if not _known_kind(kind):
                raise ValueError("Expected a known kind for each authorized source")
            kinds[key] = kind
    kind_sets = {}
    if source_kind_sets is not None:
        if not isinstance(source_kind_sets, Mapping):
            raise ValueError("Expected a source_kind_sets mapping")
        kind_sets = {key: _kind_set(source_kind_sets.get(key)) for key in grouped}
    kind_refs = {}
    if source_kind_refs is not None:
        if not isinstance(source_kind_refs, Mapping):
            raise ValueError("Expected a source_kind_refs mapping")
        kind_refs = {key: _kind_pair_set(source_kind_refs.get(key), "reference") for key in grouped}
    kind_versions = {}
    if source_kind_versions is not None:
        if not isinstance(source_kind_versions, Mapping):
            raise ValueError("Expected a source_kind_versions mapping")
        kind_versions = {key: _kind_pair_set(source_kind_versions.get(key), "version")
                         for key in grouped}
    kind_version_refs = {}
    if source_kind_version_refs is not None:
        if not isinstance(source_kind_version_refs, Mapping):
            raise ValueError("Expected a source_kind_version_refs mapping")
        kind_version_refs = {key: _kind_version_ref_set(source_kind_version_refs.get(key))
                             for key in grouped}
    show_kind = dict.fromkeys(grouped, include_kind is True)
    if source_include_kind is not None:
        if not isinstance(source_include_kind, Mapping):
            raise ValueError("Expected a source_include_kind mapping")
        for key in grouped:
            flag = source_include_kind.get(key, False)
            if type(flag) is not bool:
                raise ValueError("Expected a boolean kind flag for each supplied source")
            show_kind[key] = show_kind[key] or flag
    limits = dict.fromkeys(grouped, limit)
    if source_limits is not None:
        if not isinstance(source_limits, Mapping):
            raise ValueError("Expected a source_limits mapping")
        for key in grouped:
            value = source_limits.get(key)
            if type(value) is not int or value < 1:
                raise ValueError("Expected a positive integer limit for each authorized source")
            limits[key] = min(limit, value)
    refs = {}
    if source_refs is not None:
        if not isinstance(source_refs, Mapping):
            raise ValueError("Expected a source_refs mapping")
        for key in grouped:
            ref = source_refs.get(key)
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("Expected a nonblank reference for each authorized source")
            refs[key] = ref
    ref_sets = {}
    if source_ref_sets is not None:
        if not isinstance(source_ref_sets, Mapping):
            raise ValueError("Expected a source_ref_sets mapping")
        ref_sets = {key: _string_set(source_ref_sets.get(key), "reference") for key in grouped}
    versions = {}
    if source_versions is not None:
        if not isinstance(source_versions, Mapping):
            raise ValueError("Expected a source_versions mapping")
        for key in grouped:
            version = source_versions.get(key)
            if not isinstance(version, str) or not version.strip():
                raise ValueError("Expected a nonblank version for each authorized source")
            versions[key] = version
    version_sets = {}
    if source_version_sets is not None:
        if not isinstance(source_version_sets, Mapping):
            raise ValueError("Expected a source_version_sets mapping")
        version_sets = {key: _string_set(source_version_sets.get(key), "version") for key in grouped}
    version_refs = {}
    if source_version_refs is not None:
        if not isinstance(source_version_refs, Mapping):
            raise ValueError("Expected a source_version_refs mapping")
        version_refs = {key: _version_ref_set(source_version_refs.get(key)) for key in grouped}
    excluded = {}
    if source_excluded_version_refs is not None:
        if not isinstance(source_excluded_version_refs, Mapping):
            raise ValueError("Expected a source_excluded_version_refs mapping")
        excluded = {key: _version_ref_set(source_excluded_version_refs[key])
                    for key in grouped if key in source_excluded_version_refs}
    excluded_triples = {}
    if source_excluded_kind_version_refs is not None:
        if not isinstance(source_excluded_kind_version_refs, Mapping):
            raise ValueError("Expected a source_excluded_kind_version_refs mapping")
        excluded_triples = {
            key: _kind_version_ref_set(source_excluded_kind_version_refs[key])
            for key in grouped if key in source_excluded_kind_version_refs
        }
    excluded_kind_refs = {}
    if source_excluded_kind_refs is not None:
        if not isinstance(source_excluded_kind_refs, Mapping):
            raise ValueError("Expected a source_excluded_kind_refs mapping")
        excluded_kind_refs = {
            key: _kind_pair_set(source_excluded_kind_refs[key], "reference")
            for key in grouped if key in source_excluded_kind_refs
        }
    excluded_kind_versions = {}
    if source_excluded_kind_versions is not None:
        if not isinstance(source_excluded_kind_versions, Mapping):
            raise ValueError("Expected a source_excluded_kind_versions mapping")
        excluded_kind_versions = {
            key: _kind_pair_set(source_excluded_kind_versions[key], "version")
            for key in grouped if key in source_excluded_kind_versions
        }
    kind_exclusions = excluded_triples.keys() | excluded_kind_refs.keys() | excluded_kind_versions.keys()
    for key in kind_exclusions:
        kind_sets.setdefault(key, _KNOWN_KINDS)
    fresh = dict.fromkeys(grouped, fresh_only is True)
    if source_fresh_only is not None:
        if not isinstance(source_fresh_only, Mapping):
            raise ValueError("Expected a source_fresh_only mapping")
        for key in grouped:
            flag = source_fresh_only.get(key, False)
            if type(flag) is not bool:
                raise ValueError("Expected a boolean freshness flag for each supplied source")
            fresh[key] = fresh[key] or flag
    _validate_freshness_filters(any(fresh.values()), stale_only)
    stale = dict.fromkeys(grouped, stale_only)
    if source_stale_only is not None:
        if not isinstance(source_stale_only, Mapping):
            raise ValueError("Expected a source_stale_only mapping")
        for key in grouped:
            flag = source_stale_only.get(key, False)
            _validate_freshness_filters(fresh[key], flag)
            stale[key] = stale[key] or flag
    newest = dict.fromkeys(grouped, newest_first is True)
    if source_newest_first is not None:
        if not isinstance(source_newest_first, Mapping):
            raise ValueError("Expected a source_newest_first mapping")
        for key in grouped:
            flag = source_newest_first.get(key, False)
            if type(flag) is not bool:
                raise ValueError("Expected a boolean ordering flag for each supplied source")
            newest[key] = newest[key] or flag
    if source_max_age is not None:
        if (type(as_of) is not int or max_age is not None
                or not isinstance(source_max_age, Mapping)):
            raise ValueError("Expected source_max_age mapping with integer as_of and no max_age")
        if any(type(source_max_age.get(key)) is not int or source_max_age[key] < 0
               for key in grouped):
            raise ValueError("Expected a nonnegative integer age for each authorized source")
    else:
        _validate_window(as_of, max_age, any(fresh.values()) or any(stale.values()))
    until = dict.fromkeys(grouped, as_of)
    if source_as_of is not None:
        if type(as_of) is not int or not isinstance(source_as_of, Mapping):
            raise ValueError("Expected a source_as_of mapping with integer as_of")
        for key in grouped:
            tick = source_as_of.get(key, as_of)
            if type(tick) is not int:
                raise ValueError("Expected an integer as_of for each supplied source")
            until[key] = min(tick, as_of)
    for tick in until.values():
        _validate_since(collected_since, tick)
    since = dict.fromkeys(grouped, collected_since)
    if source_collected_since is not None:
        if not isinstance(source_collected_since, Mapping):
            raise ValueError("Expected a source_collected_since mapping")
        for key in grouped:
            if key not in source_collected_since:
                continue
            tick = source_collected_since[key]
            if type(tick) is not int:
                raise ValueError("Expected an integer collection tick for each supplied source")
            _validate_since(tick, until[key])
            since[key] = tick if collected_since is None else max(tick, collected_since)
    ticks = {}
    if source_collection_ticks is not None:
        if not isinstance(source_collection_ticks, Mapping):
            raise ValueError("Expected a source_collection_ticks mapping")
        ticks = {key: _collection_ticks(source_collection_ticks.get(key)) for key in grouped}
    ref_collections = {}
    if source_ref_collections is not None:
        if not isinstance(source_ref_collections, Mapping):
            raise ValueError("Expected a source_ref_collections mapping")
        ref_collections = {key: _ref_collection_set(source_ref_collections.get(key))
                           for key in grouped}
    kind_collections = {}
    if source_kind_collections is not None:
        if not isinstance(source_kind_collections, Mapping):
            raise ValueError("Expected a source_kind_collections mapping")
        kind_collections = {key: _kind_collection_set(source_kind_collections.get(key))
                            for key in grouped}
    version_collections = {}
    if source_version_collections is not None:
        if not isinstance(source_version_collections, Mapping):
            raise ValueError("Expected a source_version_collections mapping")
        version_collections = {
            key: _string_collection_set(source_version_collections.get(key), "version")
            for key in grouped
        }
    version_ref_collections = {}
    if source_version_ref_collections is not None:
        if not isinstance(source_version_ref_collections, Mapping):
            raise ValueError("Expected a source_version_ref_collections mapping")
        version_ref_collections = {
            key: _version_ref_collection_set(source_version_ref_collections.get(key))
            for key in grouped
        }
    for row in rows:
        if not _valid_scope(row.get("scope")) or row["scope"] != scope:
            continue
        source = row.get("source")
        if not isinstance(source, str) or not source.strip():
            for group in grouped.values():
                group.append(row)
        elif source in grouped:
            if source in excluded or source in kind_exclusions:
                version, ref = row.get("version"), row.get("originalRef")
                if isinstance(version, str) and version.strip() and isinstance(ref, str) and ref.strip():
                    if (version, ref) in excluded.get(source, ()):
                        continue
                    kind = row.get("kind")
                    if _known_kind(kind) and (
                            (kind, ref) in excluded_kind_refs.get(source, ())
                            or (kind, version) in excluded_kind_versions.get(source, ())
                            or (kind, version, ref) in excluded_triples.get(source, ())):
                        continue
            grouped[source].append(row)

    sources = {
        key: query_agent_evidence(group, permissions, scope, coverage=source_coverage[key],
                                  limit=limits[key], as_of=until[key],
                                  max_age=max_age if source_max_age is None else source_max_age[key],
                                  include_kind=show_kind[key], expected_version=versions.get(key),
                                  expected_versions=version_sets.get(key),
                                  expected_kind=kinds[key], expected_kinds=kind_sets.get(key),
                                  expected_kind_refs=kind_refs.get(key),
                                  expected_kind_versions=kind_versions.get(key),
                                  expected_kind_version_refs=kind_version_refs.get(key),
                                  expected_ref=refs.get(key),
                                  expected_refs=ref_sets.get(key),
                                  expected_version_refs=version_refs.get(key),
                                  fresh_only=fresh[key], stale_only=stale[key],
                                  newest_first=newest[key],
                                  expected_collection_ticks=ticks.get(key),
                                  expected_ref_collections=ref_collections.get(key),
                                  expected_kind_collections=kind_collections.get(key),
                                  expected_version_collections=version_collections.get(key),
                                  expected_version_ref_collections=version_ref_collections.get(key),
                                  collected_since=since[key])
        for key, group in grouped.items()
    }
    statuses = {result["status"] for result in sources.values()}
    if len(sources) < len(source_coverage):
        return {"scope": scope, "status": "truncated" if "truncated" in statuses else "partial",
                "gaps": ["authorization-restricted"], "sources": sources}
    status = next(value for value in ("truncated", "partial", "complete", "no-data")
                  if value in statuses)
    return {"scope": scope, "status": status, "sources": sources}


def _checklist_items(entries, id_key):
    if not isinstance(entries, (list, tuple)) or not entries:
        raise ValueError(f"Expected a nonempty checklist of {id_key} entries")
    seen = set()
    for entry in entries:
        identifier = entry.get(id_key) if isinstance(entry, Mapping) else None
        if not isinstance(identifier, str) or not identifier.strip() or identifier in seen:
            raise ValueError(f"Expected a unique nonblank {id_key}")
        seen.add(identifier)
    return entries


def query_investigation_readiness(rows, permissions, scope, *, questions, source_grants,
                                  source_coverage, source_versions, as_of, known_at, max_age, limit=10):
    """Assess explicit question checklists against local opaque evidence references.

    Each question has a questionId and a nonempty requirements list. Each
    requirement has a requirementId, evidenceType, list of alternative sources,
    and boolean requiresObservation. IDs are unique within their lists. Rows
    use the point read fields plus evidenceType and knownAt. A candidate can
    satisfy a requirement that permits static evidence.

    The caller supplies current scope and per-scope source grants, one approved
    original version per source, and coverage for that scope, version and time.
    Pre-filter rows if authorization is finer than scope, source and version.
    as_of bounds collection and measures freshness. known_at separately bounds
    acquisition. The record limit applies per requirement and authorized source.
    The read buffers matching input rows before applying that output limit.
    A requirement needs a complete matching read from one allowed source.
    The question is ready when every requirement is confirmed.
    """
    denied = {"status": "authorization-restricted", "records": []}
    if (not _valid_scope(scope) or not isinstance(permissions, Mapping)
            or permissions.get(scope) is not True or not isinstance(source_grants, Mapping)):
        return denied

    checklist = []
    groups = {}
    for question in _checklist_items(questions, "questionId"):
        requirements = []
        for item in _checklist_items(question.get("requirements"), "requirementId"):
            evidence_type = item.get("evidenceType")
            observed = item.get("requiresObservation")
            sources = item.get("sources")
            if (not isinstance(evidence_type, str) or not evidence_type.strip()
                    or type(observed) is not bool or not isinstance(sources, (list, tuple))
                    or not sources or not all(isinstance(s, str) and s.strip() for s in sources)
                    or len(set(sources)) != len(sources)):
                raise ValueError("Expected an evidenceType, distinct sources and requiresObservation")
            allowed = [source for source in sources if source_grants.get(source) is True]
            for source in allowed:
                groups.setdefault((source, evidence_type), [])
            requirements.append((item["requirementId"], evidence_type, observed, allowed))
        checklist.append((question["questionId"], requirements))
    if not groups:
        return denied

    _validate_window(as_of, max_age, True)
    if type(known_at) is not int or type(limit) is not int or limit < 1:
        raise ValueError("Expected an integer known_at and a positive record limit")
    if not isinstance(source_coverage, Mapping) or not isinstance(source_versions, Mapping):
        raise ValueError("Expected source coverage and version mappings")
    versions = {}
    for source, _ in groups:
        version = source_versions.get(source)
        if isinstance(version, str) and version.strip():
            versions[source] = version
    for row in rows:
        if (not isinstance(row, Mapping) or not _valid_scope(row.get("scope"))
                or row["scope"] != scope):
            continue
        source, evidence_type = row.get("source"), row.get("evidenceType")
        if (isinstance(source, str) and source in versions and row.get("version") == versions[source]
                and isinstance(evidence_type, str) and (source, evidence_type) in groups):
            groups[source, evidence_type].append(row)

    assessments = []
    for question_id, requirements in checklist:
        checks = []
        for requirement_id, evidence_type, observed, allowed in requirements:
            sources = {}
            for source in allowed:
                if source not in versions:
                    sources[source] = dict(status="partial", gaps=["version-unknown"], records=[])
                    continue
                result = query_agent_evidence(
                    groups[source, evidence_type], permissions, scope,
                    coverage=source_coverage.get(source, "unknown"), limit=limit, as_of=as_of,
                    max_age=max_age, known_at=known_at, include_kind=True, fresh_only=True,
                    expected_kinds={"observed"} if observed else _CONFIRMING_KINDS,
                )
                if result["status"] == "authorization-restricted":
                    return denied
                sources[source] = dict(version=versions[source], status=result["status"],
                                       coverage=result["coverage"], gaps=result["gaps"],
                                       records=result["records"])
            status, next_checks = _investigation_followup(sources, observed)
            checks.append(dict(requirementId=requirement_id, evidenceType=evidence_type,
                               requiresObservation=observed, status=status, sources=sources,
                               nextChecks=next_checks))
        ready = all(check["status"] == "confirmed" for check in checks)
        assessments.append(dict(questionId=question_id, status="ready" if ready else "needs-evidence",
                                requirements=checks))

    ready = all(question["status"] == "ready" for question in assessments)
    return dict(status="ready" if ready else "needs-evidence", scope=scope._asdict(),
                asOf=as_of, knownAt=known_at, maxAge=max_age, limit=limit, questions=assessments)


def _investigation_followup(sources, observed):
    if any(read["status"] == "complete" for read in sources.values()):
        return "confirmed", []
    if not sources:
        return "authorization-restricted", [
            dict(action="review-access", reasons=["authorization-restricted"]),
        ]
    action = "request-observation" if observed else "request-evidence"
    checks = []
    for source, read in sources.items():
        status, gaps = read["status"], read["gaps"]
        if status == "truncated":
            checks.append(dict(source=source, action="narrow-query", reasons=[status, *gaps]))
        else:
            checks.append(dict(source=source, action=action, reasons=gaps or [status]))
    return "needs-evidence", checks


def _brief_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 96 and value == value.strip()
            and all(c.isalnum() or c in "_.:@/ -" for c in value))


def _brief_ticks(*values):
    return all(type(v) is int and abs(v) < 2**53 for v in values)


def _brief_candidates(asset):
    rows = asset["candidates"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        raise ValueError
    candidates, owners = {}, set()
    for row in rows:
        key = row["service"], row["deployment"]
        links = row["evidence"]
        if (not all(map(_brief_id, key)) or key in candidates or row["serviceOwnerStatus"] != "unknown"
                or not isinstance(links, list) or not 1 <= len(links) <= 20):
            raise ValueError
        sources = []
        for link in links:
            start, end, tick = link["validFrom"], link["validUntil"], link["collectedAt"]
            if (not _brief_ticks(start, end, tick) or not start <= asset["validAt"] < end
                    or tick > asset["knownAt"] or link["kind"] not in ("declared", "observed")
                    or not _brief_id(link["assetOwner"]) or not _brief_id(link["source"])):
                raise ValueError
            owners.add(link["assetOwner"])
            sources.append({"source": link["source"], "kind": link["kind"], "collectedAt": tick})
        candidates[key] = {"impactReference": f"A{len(candidates) + 1}",
                           "service": key[0], "deployment": key[1], "sources": sources,
                           "serviceOwnerStatus": "unknown"}
    if (not isinstance(asset["assetOwners"], list) or len(asset["assetOwners"]) != len(owners)
            or set(asset["assetOwners"]) != owners or asset["ownerConflict"] is not (len(owners) > 1)):
        raise ValueError
    return candidates


def _brief_events(t):
    start, end, deployed, known = t["start"], t["end"], t["deployedAt"], t["knownAt"]
    rows = t["events"]
    if (not _brief_ticks(start, end, deployed, known, t["count"]) or not start <= deployed < end
            or not isinstance(rows, list) or len(rows) > 50 or t["count"] != len(rows)):
        raise ValueError

    def phase(at):
        return "before" if at < deployed else "at" if at == deployed else "after"

    events, seen = [], set()
    for row in rows:
        ref, at, learned = row["reference"], row["occurredAt"], row["knownAt"]
        if (not _brief_id(ref) or not ref.isascii() or not all(c.isalnum() or c in "_.-" for c in ref)
                or ref in seen or row["source"] != "synthetic"
                or not _brief_ticks(at, learned, row["delaySeconds"]) or not start <= at < end
                or not at <= learned <= known or row["delaySeconds"] != learned - at
                or row["occurredPhase"] != phase(at) or row["knownPhase"] != phase(learned)):
            raise ValueError
        seen.add(ref)
        events.append({k: row[k] for k in ("reference", "source", "occurredAt", "knownAt",
                                           "occurredPhase", "knownPhase", "delaySeconds")})
    return sorted(events, key=lambda event: event["occurredAt"])


def incident_brief(impact, timeline, *, origin, environment):
    """Summarize pre-authorized timeline-view results. Only synthetic events are supported."""
    unknown = {"status": "mapping_unknown"}
    try:
        if "restricted" in (impact["status"], timeline["status"]):
            return {"status": "restricted"}
        if origin != "synthetic" or impact["status"] != "candidates":
            return unknown
        if impact["environment"] != environment:
            return {"status": "mismatch"}
        if timeline["status"] == "partial" and timeline.get("reason") == "gap":
            return {"status": "partial", "reason": "gap"}
        if timeline["status"] != "complete":
            return unknown
        resource = impact["resource"]
        if (not isinstance(resource, list) or len(resource) != 3
                or not all(map(_brief_id, [impact["organization"], environment, *resource]))
                or not _brief_ticks(impact["validAt"], impact["knownAt"], timeline["knownAt"])):
            raise ValueError
        selected = timeline["service"], timeline["deployment"]
        candidates = _brief_candidates(impact)
        if (any(impact[k] != timeline[k] for k in ("organization", "environment", "resource"))
                or timeline["deployedAt"] != impact["validAt"] or selected not in candidates
                or timeline["knownAt"] < max(impact["validAt"], impact["knownAt"])):
            return {"status": "mismatch"}
        events = _brief_events(timeline)
        return {"status": "ready", "origin": origin, "organization": impact["organization"],
                "environment": environment, "resource": list(resource), "deployedAt": impact["validAt"],
                "mappingKnownAt": impact["knownAt"], "knownAt": timeline["knownAt"],
                "window": [timeline["start"], timeline["end"]],
                "assetOwners": sorted(impact["assetOwners"]), "ownerConflict": impact["ownerConflict"],
                "candidates": list(candidates.values()), "service": selected[0], "deployment": selected[1],
                "selectedImpact": candidates[selected]["impactReference"],
                "events": events, "cause": "unknown",
                "nextCheck": "배포 전후에 같은 요청이 실행된 빌드와 지연 시간을 대조하세요."}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"status": "invalid"}
