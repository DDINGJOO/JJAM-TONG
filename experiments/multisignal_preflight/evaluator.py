"""Pure synthetic preflight evaluator; no product adapter, file access, or defaults."""
import math
import re
from datetime import datetime, timezone


SIGNALS = ("metrics", "logs", "traces")
PROFILE_KINDS = ("cpu", "allocation", "heap", "wallClock", "lock")
BUDGETS = ("load", "duration", "appImpact", "ingestAndQueryLatency", "storage", "queue", "dropRetry", "stopRecover")
PLACEHOLDERS = {"", "required", "required-or-not-applicable", "unconfirmed", "unsupported", "unknown", "n/a", "none", "tbd"}
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _path(value, path):
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _text(value):
    return isinstance(value, str) and value.strip().lower() not in PLACEHOLDERS


def _budget(value):
    if not isinstance(value, dict):
        return False
    number, unit, basis = value.get("value"), value.get("unit"), value.get("selectionBasis")
    return (isinstance(number, (int, float)) and not isinstance(number, bool)
            and math.isfinite(number) and number >= 0 and _text(unit) and _text(basis))


def manifest_gate(manifest, expected_fixture_sha256=None, expected_oracle_sha256=None):
    """Validate a typed synthetic manifest against caller-supplied fixture/oracle digests."""
    reasons = []
    if not isinstance(manifest, dict):
        return {"executionBlocked": True, "blockedReasons": ["invalid-manifest"]}
    required = (("candidateId",), ("productVersion",), ("imageDigest",), ("collectorVersion",),
                ("sdkVersion",), ("schemaVersion",), ("licenseEvidence",), ("environment", "java"),
                ("environment", "os"), ("environment", "resources"), ("environment", "context"),
                ("collection", "sampling"), ("collection", "retention"), ("collection", "rawOrCacheOwner"))
    for path in required:
        if not _text(_path(manifest, path)):
            reasons.append("missing-or-invalid:" + ".".join(path))
    for signal in SIGNALS:
        if _path(manifest, ("signals", signal)) != "SUPPORTED":
            reasons.append("missing-or-unsupported:signals." + signal)
    for kind in PROFILE_KINDS:
        if _path(manifest, ("signals", "profiles", kind)) != "SUPPORTED":
            reasons.append("missing-or-unsupported:signals.profiles." + kind)
    hashes = (("fixtureSha256", expected_fixture_sha256), ("oracleSha256", expected_oracle_sha256))
    for field, expected in hashes:
        actual = manifest.get(field)
        if not isinstance(actual, str) or not SHA256.fullmatch(actual):
            reasons.append("invalid-sha256:" + field)
        elif not isinstance(expected, str) or not SHA256.fullmatch(expected) or actual != expected:
            reasons.append("sha256-mismatch:" + field)
    for budget in BUDGETS:
        if not _budget(_path(manifest, ("budget", budget))):
            reasons.append("missing-or-invalid:budget." + budget)
    return {"executionBlocked": bool(reasons), "blockedReasons": reasons}


def _at(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value):
        raise ValueError("timestamp must be UTC-Z with seconds 00..59 and at most six fractional digits")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    if parsed.tzinfo != timezone.utc:
        raise ValueError("timestamp must be UTC")
    return parsed


def _invalid():
    return {"access": "GRANTED", "status": "UNRESOLVED", "relation": "UNRESOLVED", "sourceRefs": [], "reason": "invalid-input"}


def _partial(refs, relation="UNRESOLVED", control=None):
    result = {"access": "GRANTED", "status": "PARTIAL", "relation": relation, "sourceRefs": refs, "reason": "requested-signals-incomplete"}
    if control:
        result["control"] = control
    return result


def _link(value):
    return (isinstance(value, dict) and bool(value)
            and set(value) <= {"traceId", "spanId"}
            and all(_text(identifier) for identifier in value.values()))


def _record_valid(item):
    if not isinstance(item, dict) or not all(_text(item.get(key)) for key in ("signal", "sourceRef", "tenant", "build")):
        return False
    if "link" in item and not _link(item["link"]):
        return False
    if not isinstance(item.get("available"), bool):
        return False
    try:
        _at(item.get("observedAt"))
        if item.get("expiresAt") is not None:
            _at(item["expiresAt"])
    except (TypeError, ValueError):
        return False
    return True


def evaluate(case):
    """Evaluate explicit requested signals without recognizing scenario IDs or source names."""
    if not isinstance(case, dict) or not isinstance(case.get("request"), dict):
        return _invalid()
    request = case["request"]
    authorization = request.get("authorization")
    # This precedes evidence parsing, preventing denied callers from probing it.
    if (not isinstance(authorization, dict) or authorization.get("state") != "GRANTED"
            or not _text(authorization.get("tenant")) or authorization.get("tenant") != request.get("tenant")):
        reason = "authorization-revoked" if isinstance(authorization, dict) and authorization.get("state") == "REVOKED" else "authorization-denied"
        return {"access": "DENIED", "reason": reason}
    try:
        if not _text(request.get("tenant")) or not _text(request.get("build")):
            return _invalid()
        now = _at(request.get("at"))
        if "correlation" in request and not _link(request["correlation"]):
            return _invalid()
        required = request.get("requiredSignals")
        if not isinstance(required, list) or not required or any(signal not in SIGNALS + ("profiles",) for signal in required) or len(set(required)) != len(required):
            return _invalid()
        evidence = case.get("evidence")
        if not isinstance(evidence, list) or not all(_record_valid(item) for item in evidence):
            return _invalid()
        control_input = case.get("control", {})
        if not isinstance(control_input, dict) or any(not isinstance(control_input[key], bool) for key in ("overload", "stopRequested") if key in control_input):
            return _invalid()
        window = request.get("windowSeconds", 0)
        if not isinstance(window, (int, float)) or isinstance(window, bool) or not math.isfinite(window) or window < 0:
            return _invalid()
    except (TypeError, ValueError):
        return _invalid()

    matching = [item for item in evidence if item["tenant"] == request["tenant"] and item["build"] == request["build"] and item["signal"] in required]
    if not matching:
        return {"access": "GRANTED", "status": "UNRESOLVED", "relation": "UNRESOLVED", "sourceRefs": []}
    usable, incomplete = [], False
    for item in matching:
        active = item["available"] and (not item.get("expiresAt") or _at(item["expiresAt"]) > now)
        if active:
            usable.append(item)
        else:
            incomplete = True
    for signal in required:
        if not any(item["signal"] == signal for item in usable):
            incomplete = True

    correlation = request.get("correlation")
    direct = [item for item in usable
              if correlation and item.get("link") == correlation
              and (item["signal"] != "metrics" or "traceId" in correlation)]
    if direct:
        relation, refs = "DIRECT", [item["sourceRef"] for item in direct]
    else:
        candidates = [item for item in usable if abs((_at(item["observedAt"]) - now).total_seconds()) <= window]
        relation, refs = ("TIME_WINDOW_CANDIDATE", [item["sourceRef"] for item in candidates]) if candidates else ("UNRESOLVED", [])
    control = "STOPPED" if control_input.get("overload") and control_input.get("stopRequested") else None
    if incomplete:
        return _partial(refs, relation, control)
    if not refs:
        return {"access": "GRANTED", "status": "UNRESOLVED", "relation": "UNRESOLVED", "sourceRefs": []}
    return {"access": "GRANTED", "status": "COMPLETE", "relation": relation, "sourceRefs": refs}
