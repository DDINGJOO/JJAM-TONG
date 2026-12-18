"""Read the recorded v1 screen and join using independently trusted digests."""
from hashlib import sha256
import json

from .agent_evidence import Scope, _valid_scope, _brief_candidates, _brief_id, _brief_ticks, query_agent_evidence
from .flow_collect import _read, _unique
from .flow_join import _relations
from .flow_store import _HASH, _LIMIT, _SCHEMA, _history, _require, _validate


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _load(path, pin, stage):
    raw = _read(path, _LIMIT)
    _require(sha256(raw).hexdigest() == pin)
    doc = json.loads(raw.decode(), object_pairs_hook=_unique)
    _require(set(doc) == {"schema", "stage", "previous", "evidence"}
             and doc["schema"] == _SCHEMA and doc["stage"] == stage)
    return doc


def _verified_join(join):
    evidence = join["evidence"]
    _require(set(evidence) == {"origin", "collectionSha256", "stored", "relations"}
             and evidence["origin"] == "recorded"
             and _HASH.fullmatch(evidence["collectionSha256"]))
    stored = evidence["stored"]
    _validate(stored)
    store = dict(schema=_SCHEMA, stage="store", previous=evidence["collectionSha256"],
                 evidence=stored)
    _require(sha256(_canonical(store)).hexdigest() == join["previous"])
    traces = stored["traces"]
    expected = [_relations(t, stored["buildSha256"], None, {}) for t in traces]
    _require(evidence["relations"] == expected)
    return stored


def _verified(screen, join, join_pin):
    receipt = screen["evidence"]
    evidence = join["evidence"]
    _require(set(receipt) == {"joinSha256", "join", "screen"}
             and screen["previous"] == receipt["joinSha256"] == join_pin
             and _canonical(receipt["join"]) == _canonical(evidence))
    stored = _verified_join(join)
    traces = stored["traces"]
    summary = receipt["screen"]
    widths = summary["widths"]
    _require(isinstance(widths, list) and widths and
             all(type(w) is int and w > 0 for w in widths))
    expected_screen = dict(keyboard=True, widths=widths, requests=len(traces),
                           matchedSpans=stored["matchedSpans"], verifiedBuild=bool(traces),
                           unknown=["deployment", "assets", "events"] if traces else [])
    _require(_canonical(summary) == _canonical(expected_screen))
    return stored


def analyze_flow(screen_path, screen_pin, join_path, join_pin, *, scope, permissions):
    """Scope is a caller's local review partition, never observed deployment metadata.

    Use the pinned join as the service key and the stored build as version.
    Tick identifies the review, not collection time. No operational grants follow.
    """
    if (not isinstance(scope, Scope) or scope.service != join_pin or
            permissions.get(scope) is not True):
        return {"status": "authorization-restricted", "requests": []}
    try:
        screen = _load(screen_path, screen_pin, "screen")
        join = _load(join_path, join_pin, "join")
        stored = _verified(screen, join, join_pin)
    except (KeyError, TypeError, RecursionError, ValueError):
        raise ValueError("Invalid screen or join evidence") from None
    _require(scope.build == stored["buildSha256"])
    return _query(stored, scope, permissions, join_pin)


def analyze_pair(record_path, first_path, first_pin, second_path, second_pin, *,
                 first_scope, second_scope, permissions, request_permissions):
    """Replay a browser selection against two independently pinned recorded joins.

    The caller supplies current file grants by Scope and request grants by
    (Scope, trace digest), including permission to check for absence on each side.
    The checksum only detects corruption. Neither file confers access.
    """
    denied = {"status": "authorization-restricted"}
    sides = ((first_path, first_pin, first_scope), (second_path, second_pin, second_scope))
    if (not isinstance(permissions, dict) or not isinstance(request_permissions, dict)
            or any(not _valid_scope(scope) or scope.service != pin
                   or permissions.get(scope) is not True for _, pin, scope in sides)
            or first_scope[:2] != second_scope[:2] or first_scope.tick != second_scope.tick):
        return denied
    try:
        record = json.loads(_read(record_path, 4096).decode(), object_pairs_hook=_unique)
        _require(isinstance(record, dict))
        checksum = record.pop("checksum")
        trace = record["traceSha256"]
        _require(_HASH.fullmatch(trace) and record == dict(
            schema="jjamtong.pair.v1", firstSha256=first_pin,
            secondSha256=second_pin, traceSha256=trace)
            and sha256(_canonical(record)).hexdigest() == checksum)
        if any(request_permissions.get((scope, trace)) is not True for _, _, scope in sides):
            return denied
        observations = []
        for path, pin, scope in sides:
            stored = _verified_join(_load(path, pin, "join"))
            _require(stored["status"] != "mismatch" and
                     stored["buildSha256"] == scope.build == first_scope.build)
            row = next((t for t in stored["traces"] if t["traceSha256"] == trace), None)
            observations.append(dict(fileSha256=pin, sourceSha256=stored["sourceSha256"],
                                     logSha256=stored["logSha256"], coverage=stored["status"],
                                     observation=row))
        _require(any(side["observation"] for side in observations))
    except (KeyError, TypeError, RecursionError, ValueError, OSError):
        return {"status": "invalid-evidence"}
    complete = all(side["observation"] and side["coverage"] == "matched"
                   for side in observations)
    return dict(status="complete" if complete else "partial", buildSha256=first_scope.build,
                first=observations[0], second=observations[1])


def _digest(previous, evidence):
    doc = dict(schema=_SCHEMA, stage="improve", previous=previous, evidence=evidence)
    return sha256(_canonical(doc)).hexdigest()


def _verified_history(screen, join_pin, refresh_pin):
    receipt = screen["evidence"]
    _require(set(receipt) == {"join", "joinSha256", "storeSha256", "screen"}
             and screen["previous"] == receipt["joinSha256"] == join_pin)
    join = receipt["join"]
    _require(set(join) == {"history", "refreshSha256", "origin", "relations"}
             and join["origin"] == "recorded")
    history = join["history"]
    refresh = history["refresh"]
    analysis = history["analysisSha256"]
    _require(history == _history(refresh, analysis)
             and _digest(analysis, refresh) == join["refreshSha256"]
             and _digest(join["refreshSha256"], history) == receipt["storeSha256"]
             and _digest(receipt["storeSha256"], join) == join_pin)
    current = refresh["collection"]
    traces = current["traces"]
    _require(join["relations"] == [_relations(t, current["buildSha256"], None, {})
                                  for t in traces])
    summary = receipt["screen"]
    widths = summary["widths"]
    _require(isinstance(widths, list) and widths and
             all(type(w) is int and w > 0 for w in widths))
    expected = dict(keyboard=True, widths=widths, requests=len(traces),
                    matchedSpans=current["matchedSpans"], refresh=refresh["status"],
                    deployment="unknown", assets="unknown", events="unknown",
                    comparison="unknown")
    if refresh_pin is not None:
        _require(refresh_pin == join["refreshSha256"])
        expected["verifiedRefreshSha256"] = refresh_pin
    _require(_canonical(summary) == _canonical(expected))
    return history


def analyze_history(screen_path, screen_pin, join_pin, *, scope, permissions, refresh_pin=None):
    """Supply an independent refresh digest for a screen that verified the refresh.

    Omit it only for legacy screens without verifiedRefreshSha256.
    """
    if (not isinstance(scope, Scope) or scope.service != join_pin or
            permissions.get(scope) is not True):
        return {"status": "authorization-restricted", "requests": []}
    try:
        history = _verified_history(_load(screen_path, screen_pin, "improve"), join_pin,
                                    refresh_pin)
    except (KeyError, TypeError, RecursionError, ValueError):
        raise ValueError("Invalid history or screen evidence") from None
    refresh = history["refresh"]
    current = refresh["collection"]
    _require(scope.build == current["buildSha256"])
    result = _query(current, scope, permissions, join_pin)
    if result["status"] != "authorization-restricted":
        delta = refresh["delta"]
        result.update(refresh=refresh["status"], sampleSha256=history["sampleSha256"],
                      addedRequests=len(delta["added"]) if delta is not None else None,
                      inputs={k: current[k] for k in ("sourceSha256", "logSha256")})
        if refresh_pin is not None:
            result["verifiedRefreshSha256"] = refresh_pin
    return result


def _query(stored, scope, permissions, join_pin):
    traces = stored["traces"]
    rows = (dict(scope=scope, originalRef=t["traceSha256"], source="recorded",
                 version=scope.build, kind="observed") for t in traces)
    result = query_agent_evidence(rows, permissions, scope, expected_kind="observed",
                                  include_kind=True, limit=512)
    if result["status"] == "authorization-restricted":
        return {"status": result["status"], "requests": []}
    _require(len(result["records"]) == len(traces))
    requests = []
    for number, (record, trace) in enumerate(zip(result["records"], traces), 1):
        _require(record["originalRef"] == trace["traceSha256"])
        requests.append(dict(number=number, ref=record["originalRef"], spans=trace["spanCount"],
                             kind=record["kind"], startUnixNano=trace["startUnixNano"],
                             spanWindowNs=int(trace["endUnixNano"]) - int(trace["startUnixNano"])))
    return dict(status="partial" if traces else "unresolved", source="recorded",
                joinSha256=join_pin, buildSha256=scope.build, collection=stored["status"],
                requests=requests, queryGaps=result["gaps"], comparison="unknown",
                missing=["organization", "environment", "service", "deployment", "assets",
                         "events", "beforeAfterSamples", "collectionTime"])


def _change_rows(data):
    rows = data["changes"]
    valid, known = data["validAt"], data["knownAt"]
    _require(isinstance(rows, list) and len(rows) <= 200
             and all(isinstance(t, list) and len(t) == 2 and _brief_ticks(*t)
                     for t in (valid, known))
             and valid[0] < valid[1] and known[0] <= known[1]
             and all(v <= k for v, k in zip(valid, known)))
    resources, slots = [set(), set()], [set(), set()]
    for index, row in enumerate(rows, 1):
        left, right = row["before"], row["after"]
        _require(row["reference"] == f"R{index}" and (left or right))
        for i, side in enumerate((left, right)):
            if side is None:
                continue
            resource = side["resource"]
            _require(isinstance(resource, list) and len(resource) == 3
                     and all(map(_brief_id, [*resource, side["slot"], side["source"],
                                             side["deployment"], side["build"]]))
                     and _brief_ticks(side["collectedAt"]) and side["collectedAt"] <= known[i]
                     and tuple(resource) not in resources[i] and side["slot"] not in slots[i])
            resources[i].add(tuple(resource))
            slots[i].add(side["slot"])
        if left is None or right is None:
            kind = "created" if left is None else "deleted"
        elif left["resource"] != right["resource"]:
            _require(left["slot"] == right["slot"])
            kind = "replaced"
        elif left["slot"] != right["slot"] or left["deployment"] != right["deployment"]:
            kind = "moved"
        else:
            _require(left["build"] != right["build"])
            kind = "build_changed"
        _require(row["kind"] == kind)
    for row in rows:
        if row["kind"] in ("created", "replaced"):
            _require(tuple(row["after"]["resource"]) not in resources[0])
        if row["kind"] in ("deleted", "replaced"):
            _require(tuple(row["before"]["resource"]) not in resources[1])
    return {row["reference"]: row for row in rows}


def _investigation(side, scope, known):
    link = side.get("related")
    if not link:
        return {"status": "unknown"}
    impact = link["impact"]
    if impact["status"] in ("restricted", "partial", "unknown"):
        return {"status": impact["status"]}
    _require(impact["status"] == "candidates")
    request = link["request"]
    for item in (request, impact):
        if (not _brief_ticks(item["validAt"], item["knownAt"])
                or (item["organization"], item["environment"], item["resource"],
                    item["validAt"], item["knownAt"]) !=
                   (scope.organization, scope.environment, side["resource"], scope.tick, known)):
            return {"status": "mismatch"}
    primary = scope.service, side["deployment"]
    candidates = _brief_candidates(impact)
    if (primary not in candidates or (request["service"], request["deployment"]) != primary
            or request["build"] != scope.build):
        return {"status": "mismatch"}
    _require(_brief_id(request["reference"]) and _brief_id(request["source"]))
    order = []
    for key in sorted(candidates, key=lambda k: (k != primary, k)):
        candidate = candidates[key]
        candidate.pop("impactReference")
        if key == primary:
            candidate.update(request=request["reference"], requestSource=request["source"],
                             check="해당 요청의 지연을 같은 빌드의 변경 전후 표본과 비교한다.",
                             counterexample="변경 전부터 같은 지연이 있었다면 변경 원인 가설이 약해진다.")
        else:
            candidate.update(check="공유 자산을 실제로 사용한 배포와 요청을 먼저 확인한다.",
                             counterexample="해당 시점에 다른 자원을 사용했다면 이 영향 후보에서 제외한다.")
        order.append(candidate)
    return dict(status="candidates", investigation=order, ownerConflict=impact["ownerConflict"],
                assetOwners=sorted(impact["assetOwners"]))


def change_brief(path, pin, *, origin, reference, phase, scope, permissions):
    """Read one side of a pinned change view. A grant covers the local review
    of that scope, including its supplied synthetic asset mapping. Other
    deployments never inherit the selected request or its build.
    """
    if (not isinstance(scope, Scope) or not _brief_ticks(scope.tick)
            or not all(map(_brief_id, scope[:-1])) or permissions.get(scope) is not True):
        return {"status": "restricted"}
    try:
        doc = _load(path, pin, "change_view")
        evidence = doc["evidence"]
        screen = evidence["screen"]
        _require(_HASH.fullmatch(doc["previous"]) and screen["inputSha256"] == doc["previous"])
        _require(phase in ("before", "after") and origin in ("actual", "synthetic", "syntheticControl"))
        data = (screen[origin] if origin == "syntheticControl"
                else evidence["resource_changes"][origin])
        if data["status"] != "complete":
            _require(data["status"] in ("unknown", "partial", "restricted", "mismatch")
                     and data["changes"] == [])
            return dict(origin=origin, status=data["status"])
        # The v1 receipt has screen references for the synthetic inventory only.
        if origin == "actual":
            return {"status": "unsupported"}
        rows = _change_rows(data)
        if origin == "synthetic":
            _require(list(rows) == screen["references"])
        if (data["organization"], data["environment"], data["service"]) != scope[:3]:
            return {"status": "mismatch"}
        if not rows:
            return {"status": "empty"}
        row = rows[reference]
        side = row[phase]
        i = int(phase == "after")
        if (not side or scope != Scope(data["organization"], data["environment"],
                                       data["service"], side["build"], data["validAt"][i])):
            return {"status": "mismatch"}
        known = data["knownAt"][i]
        result = _investigation(side, scope, known)
        if result["status"] in ("restricted", "mismatch"):
            return {"status": result["status"]}
        if result["status"] == "candidates":
            result.update(scope=list(scope), inputSha256=doc["previous"])
        return dict(result, origin=origin, reference=reference, phase=phase, kind=row["kind"],
                    deployment=side["deployment"], source=side["source"], collectedAt=side["collectedAt"],
                    validAt=scope.tick, knownAt=known, cause="unknown")
    except (KeyError, TypeError, RecursionError, ValueError):
        raise ValueError("Invalid change view evidence") from None


def counterexample_readiness(briefs, *, origin, reference, before, after, permissions, minimum):
    """Count independent primary request references in trusted change_brief results.

    The caller selects the latency comparison by change and two authorized scopes.
    Readiness says nothing about the measured latency or the cause.
    """
    for scope in (before, after):
        if (not isinstance(scope, Scope) or not _brief_ticks(scope.tick)
                or not all(map(_brief_id, scope[:-1])) or permissions.get(scope) is not True):
            return {"status": "restricted"}
    _require(type(minimum) is int and 1 <= minimum <= 100
             and isinstance(briefs, list) and len(briefs) <= 200
             and origin in ("actual", "synthetic", "syntheticControl") and _brief_id(reference))
    if before[:-1] != after[:-1] or before.tick >= after.tick:
        return {"status": "mismatch", "reason": "scope"}
    samples = {"before": {}, "after": {}}
    inputs = set()
    deployments = {}
    for row in briefs:
        if row.get("origin") != origin or row.get("reference") not in (None, reference):
            return {"status": "mismatch", "reason": "selection"}
        if row.get("status") != "candidates" or not row.get("scope"):
            return {"status": "unknown", "reason": "missing_link"}
        phase = row.get("phase")
        scope = before if phase == "before" else after
        if (phase not in samples or row["scope"] != list(scope) or row.get("reference") != reference
                or not _brief_ticks(row.get("validAt")) or row["validAt"] != scope.tick):
            return {"status": "mismatch", "reason": "scope"}
        primary = [item for item in row["investigation"] if "request" in item]
        if len(primary) != 1 or not _HASH.fullmatch(row.get("inputSha256", "")):
            return {"status": "unknown", "reason": "missing_link"}
        item = primary[0]
        if (item["service"] != scope.service or item["deployment"] != row["deployment"]
                or not all(map(_brief_id, (item["request"], item["requestSource"],
                                           item.get("deployment")))) or not item.get("counterexample")):
            return {"status": "mismatch", "reason": "candidate"}
        inputs.add((row["inputSha256"], row["kind"]))
        if (deployments.setdefault(phase, item["deployment"]) != item["deployment"]
                or samples[phase].setdefault(item["request"], item["requestSource"]) != item["requestSource"]):
            return {"status": "mismatch", "reason": "conflicting_evidence"}
    if len(inputs) > 1:
        return {"status": "mismatch", "reason": "input"}
    if samples["before"].keys() & samples["after"].keys():
        return {"status": "mismatch", "reason": "shared_request"}
    count = min(map(len, samples.values()))
    return dict(status="ready" if count >= minimum else "insufficient",
                reason="threshold_met" if count >= minimum else "too_few" if count else "empty_phase",
                reference=reference, origin=origin, minimum=minimum, samples=samples,
                deployments=deployments, cause="unknown")
