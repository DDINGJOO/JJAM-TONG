"""Focused regression checks for the synthetic multi-signal preflight contract."""
import copy
import hashlib
import json
from pathlib import Path

if __package__:
    from .evaluator import evaluate, manifest_gate
else:
    from evaluator import evaluate, manifest_gate

ROOT = Path(__file__).parent
DENIAL_KEYS = {"sourceRef", "sourceRefs", "relation", "count", "exists", "content", "evidence"}


def load(name):
    return json.loads((ROOT / name).read_text())


def digest(name):
    return hashlib.sha256((ROOT / name).read_bytes()).hexdigest()


def valid_manifest(fixture):
    return copy.deepcopy(fixture["validSyntheticManifest"])


def main():
    fixture, oracle = load("fixture-v1.json"), load("oracle-v1.json")
    assert fixture["synthetic"] is True
    assert fixture["signals"] == ["metrics", "logs", "traces", "profiles"]
    assert [case["id"] for case in fixture["scenarios"]] == [f"S0{i}" for i in range(1, 9)]
    assert oracle["provenance"] == "synthetic-reference-expectations; no human participation or candidate evaluation established"
    assert set(oracle["cases"]) == {case["id"] for case in fixture["scenarios"]}

    assert manifest_gate(fixture["unconfiguredManifest"], "a" * 64, "b" * 64)["executionBlocked"] is True
    manifest = valid_manifest(fixture)
    assert manifest_gate(manifest, manifest["fixtureSha256"], manifest["oracleSha256"]) == {"executionBlocked": False, "blockedReasons": []}
    missing_signals = valid_manifest(fixture); del missing_signals["signals"]
    assert manifest_gate(missing_signals, "a" * 64, "b" * 64)["executionBlocked"] is True
    omitted_profile = valid_manifest(fixture); del omitted_profile["signals"]["profiles"]["lock"]
    assert manifest_gate(omitted_profile, "a" * 64, "b" * 64)["executionBlocked"] is True
    unsupported = valid_manifest(fixture); unsupported["signals"]["logs"] = "UNCONFIRMED"
    assert manifest_gate(unsupported, "a" * 64, "b" * 64)["executionBlocked"] is True
    wrong_hash = valid_manifest(fixture); wrong_hash["fixtureSha256"] = "A" * 64
    assert manifest_gate(wrong_hash, "a" * 64, "b" * 64)["executionBlocked"] is True
    for invalid_value in ("1", True, float("nan"), -1):
        invalid_budget = valid_manifest(fixture)
        invalid_budget["budget"]["load"]["value"] = invalid_value
        assert manifest_gate(invalid_budget, "a" * 64, "b" * 64)["executionBlocked"] is True
    invalid_unit = valid_manifest(fixture); invalid_unit["budget"]["duration"]["unit"] = "n/a"
    assert manifest_gate(invalid_unit, "a" * 64, "b" * 64)["executionBlocked"] is True

    for case in fixture["scenarios"]:
        expected = oracle["cases"][case["id"]]
        assert evaluate(case) == expected["agentApi"], case["id"]
        assert expected["humanUi"] == "NOT_RUN", case["id"]
        if expected["agentApi"]["access"] == "DENIED":
            assert not (DENIAL_KEYS & set(expected["agentApi"])), case["id"]

    # Directness is per record: an unlinked same-scope record is not returned as DIRECT.
    direct = copy.deepcopy(fixture["scenarios"][0])
    direct["evidence"].append({"signal": "metrics", "sourceRef": "unlinked-same-scope", "tenant": "scope-north", "build": "build-amber", "observedAt": "2026-01-10T09:59:59Z", "available": True})
    assert evaluate(direct)["sourceRefs"] == ["metric-lantern"]
    # Time candidates include only in-window records.
    time_case = copy.deepcopy(fixture["scenarios"][1])
    time_case["evidence"].append({"signal": "logs", "sourceRef": "out-of-window", "tenant": "scope-north", "build": "build-amber", "observedAt": "2026-01-10T09:58:00Z", "available": True})
    assert evaluate(time_case)["sourceRefs"] == ["log-marble"]
    # A requested signal absent, expired, or mixed unavailable is never COMPLETE.
    mixed = copy.deepcopy(fixture["scenarios"][0])
    mixed["request"]["requiredSignals"] = ["metrics", "logs"]
    mixed["evidence"].append({"signal": "logs", "sourceRef": "log-missing", "tenant": "scope-north", "build": "build-amber", "observedAt": "2026-01-10T09:59:59Z", "available": False})
    partial = evaluate(mixed)
    assert partial["status"] == "PARTIAL" and partial["reason"] == "requested-signals-incomplete"
    assert partial["sourceRefs"] == ["metric-lantern"]
    boundary = copy.deepcopy(fixture["scenarios"][5]); boundary["evidence"][0]["expiresAt"] = boundary["request"]["at"]
    assert evaluate(boundary)["status"] == "PARTIAL"
    for invalid_time in ("2026-03-03T12:00:00", "2026-03-03T12:00:00+09:00", "not-a-time", "2026-01-10 10:00:00Z", "20260110T100000Z", "2026-01-10T10:00Z", "2016-12-31T23:59:60Z", "2026-01-10T10:00:00.0000001Z"):
        malformed = copy.deepcopy(fixture["scenarios"][0]); malformed["request"]["at"] = invalid_time
        assert evaluate(malformed)["reason"] == "invalid-input"
    microsecond = copy.deepcopy(fixture["scenarios"][0])
    microsecond["request"]["at"] = "2026-01-10T10:00:00.123456Z"
    microsecond["evidence"][0]["observedAt"] = microsecond["request"]["at"]
    assert evaluate(microsecond)["status"] == "COMPLETE"
    for control in ("x", 1, [], None, {"overload": "yes"}, {"stopRequested": 1}):
        malformed_control = copy.deepcopy(fixture["scenarios"][0]); malformed_control["control"] = control
        assert evaluate(malformed_control)["reason"] == "invalid-input"
    malformed_records = copy.deepcopy(fixture["scenarios"][0]); malformed_records["evidence"].append({"signal": "metrics"})
    assert evaluate(malformed_records)["reason"] == "invalid-input"
    # Authorization short-circuits before malformed evidence is examined.
    denied_malformed = copy.deepcopy(fixture["scenarios"][6]); denied_malformed["evidence"] = "malformed"
    assert evaluate(denied_malformed) == oracle["cases"]["S07"]["agentApi"]
    wrong_build = copy.deepcopy(fixture["scenarios"][3]); wrong_build["evidence"][0]["build"] = wrong_build["request"]["build"]
    assert evaluate(wrong_build) != oracle["cases"]["S04"]["agentApi"]
    empty = copy.deepcopy(direct)
    empty["evidence"] = []
    assert evaluate(empty)["status"] == "UNRESOLVED"
    for malformed in (["trace"], {"name": "same-name"}, {"traceId": ""}, {"traceId": 42}):
        bad = copy.deepcopy(direct)
        bad["request"]["correlation"] = bad["evidence"][0]["link"] = malformed
        assert evaluate(bad)["status"] == "UNRESOLVED"
    absent = copy.deepcopy(direct)
    del absent["request"]["tenant"]
    del absent["request"]["authorization"]["tenant"]
    assert set(evaluate(absent)) == {"access", "reason"} and evaluate(absent)["access"] == "DENIED"
    plan = load("comparison-plan-v1.json")
    assert digest("comparison-plan-v1.json") == "d89cbeb62721d3499fba02ddaab36b05bf2cb7f7f0ef417132e8ac0f9c40f86e"
    assert plan["fixtureSha256"] == digest("fixture-v1.json")
    assert plan["syntheticOracleSha256"] == digest("oracle-v1.json")
    assert plan["humanOracleSha256"] is None
    assert len(plan["candidates"]) == 4
    for candidate in plan["candidates"]:
        assert candidate["executionBlocked"] and candidate["blockedReasons"]
        assert all(component in plan["images"] for component in candidate["components"])


def test_preflight():
    main()


if __name__ == "__main__":
    main()
