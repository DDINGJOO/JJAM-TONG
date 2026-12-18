"""Independently check one authenticated, four-client hour of recorded reads."""
import math
import re


def _integer(row, key, expected=None):
    value = row.get(key)
    if type(value) is not int or (expected is not None and value != expected):
        raise ValueError(f"Missing or unexpected {key}")
    return value


def _elapsed(row):
    value = row.get("elapsedMs")
    if (type(value) not in (int, float) or value < 3_600_000
            or (type(value) is float and not math.isfinite(value))):
        raise ValueError("Expected at least one hour of elapsed time")
    return value


def _successes(row):
    requests = _integer(row, "requests")
    if requests < 1 or row.get("errorBreakdown") != {}:
        raise ValueError("Expected reads without errors in every interval")
    _integer(row, "success", requests)
    for key in ("errors", "mismatches", "overload503", "timeouts"):
        _integer(row, key, 0)
    return requests


def _intervals(load, key, seconds):
    rows = load.get(key)
    if not isinstance(rows, list) or len(rows) != 3600 // seconds:
        raise ValueError(f"Incomplete {key}")
    counts = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"Invalid {key} entry")
        _integer(row, "startSeconds", i * seconds)
        _integer(row, "seconds", seconds)
        counts.append(_successes(row))
    return counts


def verify(report, expected_hashes):
    """Return verified successes. The caller checks file provenance and process exit."""
    if (not isinstance(expected_hashes, list) or len(expected_hashes) != 2
            or not all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in expected_hashes)
            or expected_hashes[0] == expected_hashes[1]):
        raise ValueError("Expected two distinct index hashes")
    if not isinstance(report, dict) or report.get("indexSha256") != expected_hashes:
        raise ValueError("Different indices or input order")
    scenarios = report.get("scenarios")
    if not isinstance(scenarios, dict) or set(scenarios) != {"authenticated"}:
        raise ValueError("Expected one authenticated scenario")
    scenario = scenarios["authenticated"]
    if not isinstance(scenario, dict) or "failed" in scenario:
        raise ValueError("Missing or failed authenticated scenario")
    observed = scenario.get("observed")
    if not isinstance(observed, dict) or not isinstance(observed.get("load"), dict):
        raise ValueError("Incomplete load report")
    load = observed["load"]
    if _elapsed(scenario) < _elapsed(load):
        raise ValueError("Load duration exceeds the scenario duration")
    for key in ("anonymous", "disabled", "previousPassword"):
        _integer(observed, key, 401)
    _integer(observed, "pendingRevocation", 503)
    _integer(observed, "revoked", 403)
    _integer(observed, "primaryMatchesPerPhase", 6)
    for key in ("referenceCases", "successfulCases", "postLoadMatches"):
        _integer(load, key, 6)
    _integer(load, "clients", 4)
    _integer(load, "seconds", 3600)
    _integer(load, "windowSeconds", 5)
    windows = _intervals(load, "windows", 5)
    minutes = _intervals(load, "minutes", 60)
    if minutes != [sum(windows[i:i + 12]) for i in range(0, len(windows), 12)]:
        raise ValueError("Minute counts differ from their five-second windows")
    total = _successes(load)
    if total != sum(minutes):
        raise ValueError("Total differs from the minute counts")
    return total
