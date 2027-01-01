"""Readiness for one fixed, authorized request sample and two published runs.

Scope pins org, environment, service, repository, commit, build and artifact_digest.
Request grants append (source, request_id) to that ordered scope tuple.
Run grants append (run,) to the scope tuple and cover the entire publication.
The service supplying these records also supplies current grants.
Sample and publication grants are checked again after history reading ends,
before outcomes are computed, including when history fails or exceeds a limit.

Supply the fixed request sample as a list or tuple of up to 256 records. The
comparison captures each row and its method IDs before advancing the sample.
Authorization and the response use those same captured records. Each
record carries the scope, source, request_id, target_at, collected_at, integer
known_at, coverage and observed_method_ids. Each run selector pins run,
index_digest, analyzer_version, schema_version and config. Supply an iterable
of original analysis publications with the scope, those fingerprints, source, target_at,
collected_at, known_at and coverage. A publisher's mapping_count is the number
of distinct observed method IDs in its methods list. Each mapping carries its
observed_method_id and an original observation analysis row (including module,
method and the run's fingerprints) in the same dict.

Only complete request and analysis coverage can establish an outcome. An
explanation covers every supplied runtime ID for that request. An absent ID
is established only from a verified complete mapping inventory.

The cutoff is inclusive. Future mapping rows are excluded before checking
their identity or grants. A visible publication with future mappings remains
incomplete unless exactly one complete visible inventory with the same header
corroborates each visible mapping. The common header and mappings retain their
earliest visible ticks. A dated publication past the cutoff is excluded. A
publication with a complete build and run identity and an explicit artifact
needs its own grant before a missing knowledge tick can block confirmation.
An incomplete build or run identity blocks confirmation for each selected run
it could belong to. An explicit build-scope mismatch, another run, or a future
knowledge tick excludes the row. Unattributed rows supply no provenance.
Identity includes the source, target and collection times, and coverage where
supplied. Runtime IDs and mappings are compared as sets. Publication identity
also includes the declared mapping count and the state of the visible
inventory. Fingerprints come from the publication service. Each publication's
comparison fields are captured before advancing the history reader.

Each request's method status links by observed_method_id to the matching
entry in runs[side]["method_evidence"], when available. Each entry holds the
authorized checks for that method once per side. For conflicting publications,
publication_index links each check to its original entry in runs[side]["records"].
Incomplete headers cannot erase conflicts already present in visible, authorized records.

Each comparison accepts up to 1,024 history rows across the entire iterable
and 16,384 raw mapping rows under visible, authorized publication headers. The
mapping cap includes duplicates and future mapping rows under those headers.
The sample accepts up to 8,192 raw request method entries across visible,
artifact-bound rows, including duplicates and competing copies. This bounds
the total to 16,384 before/after method statuses. Exceeding a limit returns a
partial result without outcome counts. After the selected run grants are
checked, an already oversized sample is rejected without reading its rows.
Sample capture reads at most one extra request or method ID to detect each
limit.
"""

from itertools import islice

from .observation_evidence import lookup_observation


_BUILD = ("org", "environment", "service", "repository", "commit", "build")
_SCOPE = _BUILD + ("artifact_digest",)
_PIN = ("run", "index_digest", "analyzer_version", "schema_version", "config")
_SOURCE = ("source", "target_at", "collected_at")
_REQUEST = _SCOPE + ("request_id",) + _SOURCE
_PUBLICATION = _SCOPE + _PIN + _SOURCE
_MAPPING = _PUBLICATION + ("module", "method", "observed_method_id")
_REQUEST_LIMIT = 256
_HISTORY_LIMIT = 1024
_MAPPING_LIMIT = 16384
_REQUEST_METHOD_LIMIT = 8192
_OUTCOMES = {
    ("explained", "explained"): "retained",
    ("unexplained", "explained"): "newly-explained",
    ("explained", "unexplained"): "explanation-gap",
}


def _fields(row, keys):
    row = row if isinstance(row, dict) else {}
    result = {}
    for key in keys:
        value = row.get(key)
        result[key] = value if isinstance(value, str) and value.strip() else None
    return result


def _grant(grants, key):
    return (isinstance(grants, (set, frozenset)) and None not in key and key in grants)


def _metadata(row, keys):
    tick = row.get("known_at")
    coverage = row.get("coverage")
    return dict(_fields(row, keys), known_at=tick if type(tick) is int else None,
                coverage=coverage if coverage in ("complete", "partial") else None)


def _remember_earliest(records, key, record):
    previous = records.get(key)
    tick = record["known_at"]
    if previous is None or (tick is not None and (
            previous["known_at"] is None or tick < previous["known_at"])):
        records[key] = record


def _snapshot_mapping(row, known_at):
    tick = row.get("known_at") if isinstance(row, dict) else None
    if type(tick) is not int:
        return None, None
    return tick, _fields(row, _MAPPING) if tick <= known_at else None


def _method_inventory(methods, expected, build, known_at, run_grants):
    inventory = {}
    if methods is None:
        return inventory, "partial"
    valid = True
    late = False
    for tick, mapping in methods:
        if tick is None:
            valid = False
            continue
        if tick > known_at:
            late = True
            continue
        # A publication grant never authorizes records from another build or run.
        run = mapping["run"]
        if (mapping["observed_method_id"] is None or run != expected["run"]
                or any(mapping[key] != expected[key] for key in _BUILD)
                or not _grant(run_grants, build + (mapping["artifact_digest"], run))):
            valid = False
            continue
        if (any(value is None for value in mapping.values())
                or any(mapping[key] != value for key, value in expected.items())):
            valid = False
        _remember_earliest(inventory, tuple(mapping.values()), dict(mapping, known_at=tick))
    if not valid:
        return inventory, "partial"
    return inventory, "time-filtered" if late else "visible"


def _method_groups(publications):
    groups = {}
    for publication_index, inventory in publications:
        for mapping in inventory.values():
            group = groups.setdefault(mapping["observed_method_id"], {})
            target = publication_index, mapping["module"], mapping["method"]
            group.setdefault(target, []).append(mapping)
    return groups


def _publication(rows, scope, pin, known_at, run_grants, *, incomplete_identity):
    """Select before checking fingerprints so conflicting copies stay observable."""
    expected = dict(scope, **pin)
    build = tuple(scope[key] for key in _BUILD)
    records, inventories = {}, {}
    undated = unbound = False
    for record, mapping_rows in rows:
        if record["known_at"] is None:
            undated = True
            continue
        if record["artifact_digest"] is None:
            unbound = True
            continue
        methods, state = _method_inventory(mapping_rows, expected, build, known_at, run_grants)
        if (state == "visible" and record["coverage"] == "complete"
                and record["mapping_count"] == len({m["observed_method_id"] for m in methods.values()})):
            state = "complete"
        identity = (tuple(record[key] for key in _PUBLICATION + ("coverage", "mapping_count")),
                    frozenset(methods), state)
        _remember_earliest(records, identity, record)
        confirmed = inventories.setdefault(identity, {})
        for key, mapping in methods.items():
            _remember_earliest(confirmed, key, mapping)

    complete_by_header = {}
    for identity in records:
        header, _, state = identity
        if state == "complete":
            complete_by_header.setdefault(header, []).append(identity)
    # Fold only unambiguous subsets into a complete original. Each visible
    # mapping can predate that original without proving the full inventory then.
    for identity in tuple(records):
        header, keys, state = identity
        if state != "time-filtered":
            continue
        matches = [full for full in complete_by_header.get(header, ()) if keys <= full[1]]
        if len(matches) == 1:
            complete, = matches
            _remember_earliest(records, complete, records.pop(identity))
            for key, mapping in inventories.pop(identity).items():
                _remember_earliest(inventories[complete], key, mapping)

    result = dict(run=pin["run"], records=list(records.values()), method_evidence={})
    if len(records) > 1:
        variants = []
        for index, (identity, record) in enumerate(records.items()):
            record["publication_index"] = index
            variants.append((index, inventories[identity]))
        return (dict(result, status="conflict", reason="conflicting-publications"),
                _method_groups(variants))

    blocker = {}
    if incomplete_identity:
        blocker = dict(reason="incomplete-analysis-identity")
    elif unbound:
        blocker = dict(missing=["artifact_digest"])
    elif undated:
        blocker = dict(reason="missing-analysis-time")
    if not records:
        return dict(result, status="unknown", **(blocker or {"reason": "no-analysis-snapshot"})), {}

    identity, record = next(iter(records.items()))
    _, _, state = identity
    differences = [key for key in expected if record[key] not in (None, expected[key])]
    missing = [key for key in _PUBLICATION if record[key] is None]
    groups = {} if differences or missing else _method_groups([(None, inventories[identity])])
    if blocker:
        return dict(result, status="unknown", **blocker), groups
    if differences:
        return dict(result, status="mismatch", differences=differences), {}
    if missing:
        return dict(result, status="unknown", missing=missing), {}

    if state != "complete":
        return dict(result, status="partial", reason="incomplete-method-map"), groups
    return dict(result, status="candidate"), groups


def _check_method(request, pin, publication_status, targets, known_at):
    status = "unknown"
    evidence = []
    for (publication_index, module, method), mappings in targets.items():
        trace = dict(request, **pin, module=module, method=method)
        checked = lookup_observation(trace, mappings, known_at=known_at,
                                     require_artifact_digest=True)
        status = checked["status"]
        for check in checked["checks"]:
            item = dict(record=dict(check["analysis"], known_at=check["known_at"]),
                        status=check["status"], differences=check["differences"],
                        missing=check["missing"]["analysis"])
            if publication_index is not None:
                item["publication_index"] = publication_index
            evidence.append(item)
    if publication_status == "conflict":
        status = "conflict" if evidence else "unknown"
    elif len(targets) > 1:
        status = "conflict"
    return dict(status=status, evidence=evidence)


def _explanation(request, pin, publication, groups, known_at):
    methods = []
    publication_status = publication["status"]
    method_evidence = publication["method_evidence"]
    default_status = "absent" if publication_status == "candidate" else "unknown"
    for method_id in request["observed_method_ids"]:
        # Eligible requests share the lookup scope. Check each group once even
        # when an incomplete header limits the reply to known conflicts.
        targets = groups.pop(method_id, None)
        if targets is not None:
            checked = _check_method(request, pin, publication_status, targets, known_at)
            if publication_status != "unknown" or checked["status"] == "conflict":
                method_evidence[method_id] = checked
        checked = method_evidence.get(method_id)
        status = default_status if checked is None else checked["status"]
        methods.append(dict(observed_method_id=method_id, status=status))

    states = {method["status"] for method in methods}
    status = "unknown"
    if publication_status == "candidate" and states <= {"candidate", "absent"}:
        status = "unexplained" if "absent" in states else "explained"
    return dict(status=status, methods=methods)


def _compare_request(rows, pins, publications, artifact_digest, known_at):
    copies = {}
    unbound = False
    for ref, ids in rows:
        if ref["artifact_digest"] is None:
            unbound = True
            continue
        ref["observed_method_ids"] = (
            sorted(set(ids)) if isinstance(ids, (tuple, list)) and ids
            and all(isinstance(value, str) and value.strip() for value in ids) else None)
        identity = (tuple(ref[key] for key in _REQUEST), ref["coverage"],
                    tuple(ref["observed_method_ids"] or ()), ref["known_at"] is None)
        _remember_earliest(copies, identity, ref)
    observations = list(copies.values())
    result = dict(status="unknown", observations=observations)
    if unbound:
        return dict(result, reason="missing-artifact")
    if len(observations) != 1:
        reason = "conflicting-requests" if observations else "no-request-snapshot"
        return dict(result, reason=reason)
    request = observations[0]
    if request["artifact_digest"] != artifact_digest:
        return dict(result, reason="artifact-mismatch")
    if any(request[key] is None for key in _REQUEST + ("known_at",)):
        return dict(result, reason="incomplete-request")
    if request["observed_method_ids"] is None:
        return dict(result, reason="missing-observed-methods")
    if request["coverage"] != "complete":
        return dict(result, reason="incomplete-request-coverage")
    for side, (publication, groups) in publications.items():
        result[side] = _explanation(request, pins[side], publication, groups, known_at)
    outcome = result["before"]["status"], result["after"]["status"]
    result["status"] = _OUTCOMES.get(outcome, "unknown")
    if outcome == ("unexplained", "unexplained"):
        result["reason"] = "no-explanation"
    return result


def _history_rows(analyses):
    if analyses is None:
        return
    # Drivers use different exception hierarchies. Translate only errors
    # raised while opening or advancing the supplied cursor.
    try:
        rows = iter(analyses)
    except TypeError:
        raise
    except Exception as error:
        raise OSError("History unavailable") from error
    while True:
        try:
            row = next(rows)
        except StopIteration:
            return
        except (TypeError, ValueError):
            raise
        except Exception as error:
            raise OSError("History unavailable") from error
        yield row


def compare_upgrade(requests, analyses, *, scope, before, after, known_at,
                    request_grants, run_grants):
    """Check the selected runs and fixed sample before and after reading history."""
    scope = _fields(scope, _SCOPE)
    build = tuple(scope[key] for key in _BUILD)
    artifact = scope["artifact_digest"]
    requested = build + (artifact,)
    pins = {"before": _fields(before, _PIN), "after": _fields(after, _PIN)}
    run_keys = {requested + (pin["run"],) for pin in pins.values()}
    if any(not _grant(run_grants, key) for key in run_keys):
        return {"status": "restricted"}
    if not isinstance(requests, (list, tuple)):
        return dict(status="unknown", reason="missing-request-sample")
    if len(requests) > _REQUEST_LIMIT:
        return dict(status="partial", reason="batch-limit")

    cutoff_valid = type(known_at) is int
    snapshot = []
    method_total = 0
    # Capture before checking row grants so overflow cannot reveal row permissions.
    for index, row in enumerate(requests, start=1):
        if index > _REQUEST_LIMIT:
            return dict(status="partial", reason="batch-limit")
        row = dict.copy(row) if isinstance(row, dict) else {}
        ref = _metadata(row, _REQUEST)
        tick = ref["known_at"]
        visible = cutoff_valid and (tick is None or tick <= known_at)
        ids = None
        if visible and ref["artifact_digest"] is not None and method_total <= _REQUEST_METHOD_LIMIT:
            supplied_ids = row.get("observed_method_ids")
            if isinstance(supplied_ids, (list, tuple)):
                remaining = _REQUEST_METHOD_LIMIT - method_total
                ids = tuple(islice(supplied_ids, remaining + 1))
                method_total += len(ids)
        snapshot.append((ref, ids, visible))
    if not snapshot:
        return dict(status="unknown", reason="missing-request-sample")

    request_keys = set()
    sample = {}
    for ref, ids, visible in snapshot:
        reference = ref["source"], ref["request_id"]
        observed_artifact = ref["artifact_digest"] or artifact
        keys = {requested + reference, build + (observed_artifact,) + reference}
        if (any(ref[key] != scope[key] for key in _BUILD)
                or any(not _grant(request_grants, key) for key in keys)):
            return {"status": "restricted"}
        request_keys.update(keys)
        rows = sample.setdefault(reference, [])
        if visible:
            rows.append((ref, ids))
    if not cutoff_valid:
        return dict(status="unknown", reason="invalid-cutoff")
    if (any(None in pin.values() for pin in pins.values())
            or pins["before"]["run"] == pins["after"]["run"]):
        return dict(status="unknown", reason="incomplete-comparison-identity")

    history = {pin["run"]: [] for pin in pins.values()}
    incomplete_runs = set()
    mapping_total = 0
    history_issue = None
    try:
        for index, row in enumerate(_history_rows(analyses), start=1):
            if index > _HISTORY_LIMIT:
                history_issue = dict(status="partial", reason="analysis-history-limit")
                break
            identity = _fields(row, _BUILD + ("run",))
            run = identity["run"]
            if run is not None and run not in history:
                continue
            if any(identity[key] not in (None, scope[key]) for key in _BUILD):
                continue
            tick = row.get("known_at") if isinstance(row, dict) else None
            if type(tick) is int and tick > known_at:
                continue
            if None in identity.values():
                incomplete_runs.update(history if run is None else (run,))
                continue
            record = _metadata(row, _PUBLICATION)
            published_artifact = record["artifact_digest"]
            if published_artifact is not None:
                key = build + (published_artifact, run)
                if not _grant(run_grants, key):
                    return {"status": "restricted"}
                run_keys.add(key)
            if record["known_at"] is None or published_artifact is None:
                history[run].append((record, None))
                continue
            methods = row.get("methods")
            mapping_rows = None
            if isinstance(methods, (list, tuple)):
                if mapping_total + len(methods) > _MAPPING_LIMIT:
                    mapping_total = _MAPPING_LIMIT + 1
                else:
                    captured = []
                    for method in methods:
                        mapping_total += 1
                        if mapping_total > _MAPPING_LIMIT:
                            break
                        captured.append(_snapshot_mapping(method, known_at))
                    mapping_rows = tuple(captured)
            count = row.get("mapping_count")
            record["mapping_count"] = count if type(count) is int else None
            history[run].append((record, mapping_rows))
    except (OSError, RuntimeError):
        history_issue = dict(status="unknown", reason="analysis-history-unavailable")
    except (TypeError, ValueError):
        history_issue = dict(status="unknown", reason="invalid-analysis-history")
    if (any(not _grant(run_grants, key) for key in run_keys)
            or any(not _grant(request_grants, key) for key in request_keys)):
        return {"status": "restricted"}
    if history_issue is not None:
        return history_issue
    if mapping_total > _MAPPING_LIMIT:
        return dict(status="partial", reason="analysis-mapping-limit")
    if method_total > _REQUEST_METHOD_LIMIT:
        return dict(status="partial", reason="request-method-limit")

    publications = {}
    for side, pin in pins.items():
        run = pin["run"]
        publications[side] = _publication(history[run], scope, pin, known_at, run_grants,
                                          incomplete_identity=run in incomplete_runs)
    counts = dict.fromkeys((*_OUTCOMES.values(), "unknown"), 0)
    results = []
    for rows in sample.values():
        result = _compare_request(rows, pins, publications, artifact, known_at)
        results.append(result)
        counts[result["status"]] += 1
    runs = {side: record for side, (record, _) in publications.items()}
    return dict(status="partial" if counts["unknown"] else "compared", scope=scope,
                known_at=known_at, runs=runs, requests=results, counts=counts)
