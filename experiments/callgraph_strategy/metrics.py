"""Truth-table metrics for the closed synthetic call-graph fixtures."""
from __future__ import annotations

from typing import Any


def _key(method: dict[str, Any]) -> tuple[str, str, str]:
    if not isinstance(method, dict) or any(not isinstance(method.get(k), str) or not method[k]
                                          for k in ("class", "name", "descriptor")):
        raise ValueError("invalid method key")
    return method["class"], method["name"], method["descriptor"]


def _pair(pair: dict[str, Any]) -> tuple[tuple[str, str, str], tuple[str, str, str]]:
    return _key(pair["caller"]), _key(pair["target"])


def _pairs(probe: dict[str, Any]) -> set[tuple[tuple[str, str, str], tuple[str, str, str]]]:
    if not isinstance(probe.get("calls"), list):
        raise ValueError("raw calls are required")
    return {_pair(record) for record in probe["calls"]}


def _failed(kind, reason):
    return {"evaluation": kind, "reason": reason, "tp": None, "fn": None, "explicitForbiddenFp": None,
            "knownUniversePrecision": None, "recall": None, "unclassifiedPredictedPairs": [],
            "rawCallsiteCount": None, "rawCallEdgeCount": None, "filteredProjectedPairCount": None}


def evaluate(probe: dict[str, Any] | None, oracle: dict[str, Any]) -> dict[str, Any]:
    """Score only declared oracle knowledge; never turn unknown predictions into FP."""
    if not isinstance(probe, dict) or probe.get("status") != "complete":
        return _failed("FAILED_INPUT", "missing or unsuccessful graph")
    try:
        raw_pairs = _pairs(probe)
    except (KeyError, TypeError, ValueError) as error:
        return _failed("FAILED_INPUT", str(error))
    try:
        callers = {_key(item) for item in oracle["scoredCallers"]}
        required = {_pair(item) for item in oracle["requiredPairs"]}
        forbidden = {_pair(item) for item in oracle["forbiddenPairs"]}
        if required & forbidden or any(pair[0] not in callers for pair in required | forbidden):
            raise ValueError("oracle sets conflict or contain an unscored caller")
        if any(m[1] in ("<init>", "<clinit>") for p in required | forbidden for m in p):
            raise ValueError("oracle projection excludes initializers")
    except (KeyError, TypeError, ValueError) as error:
        return _failed("FAILED_ORACLE", str(error))
    projected = {p for p in raw_pairs if all(m[1] not in ("<init>", "<clinit>") for m in p)}
    predicted = {pair for pair in projected if pair[0] in callers}
    tp = predicted & required
    explicit_fp = predicted & forbidden
    unclassified = predicted - required - forbidden
    encoded_unclassified = [{"caller": dict(zip(("class", "name", "descriptor"), caller)),
                             "target": dict(zip(("class", "name", "descriptor"), target))}
                            for caller, target in sorted(unclassified)]
    denominator = len(tp) + len(explicit_fp)
    return {"evaluation": "PARTIAL" if unclassified else "COMPLETE",
            "tp": len(tp), "fn": len(required - predicted), "explicitForbiddenFp": len(explicit_fp),
            "knownUniversePrecision": (len(tp) / denominator) if denominator else None,
            "recall": (len(tp) / len(required)) if required else None,
            "rawCallsiteCount": probe.get("rawApplicationCallsiteCount"),
            "rawCallEdgeCount": len(probe["calls"]),
            "filteredProjectedPairCount": len(predicted),
            "excludedInitializerPairCount": len(raw_pairs - projected),
            "unscoredProjectedPairCount": len(projected - predicted),
            "unclassifiedPredictedPairs": encoded_unclassified}
