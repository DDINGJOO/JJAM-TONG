"""Read-only health projection for an explicitly configured local capture file.

A recent heartbeat describes the polling process; it does not prove complete
telemetry collection or authenticate a build. Raw collector errors stay local.
"""
import datetime
import json
from pathlib import Path
import re

from jjamtong.platform.evidence.contracts import VersionMismatch

MAX_STATUS_BYTES = 1024 * 1024
MAX_MODULES = 32
STALE_SECONDS = 30
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
READER_CONTRACT = "docker-resource-jsonl.v2"
_CONTAINER_ABSENT = re.compile(r"CONTAINER_ABSENT:([A-Za-z0-9][A-Za-z0-9_.-]{0,127})\Z")


def _time(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid capture timestamp")
    instant = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("Capture timestamp requires timezone")
    return instant


def _integrity(item):
    reader = item.get("reader")
    historical = item.get("historicalIntegrity")
    projected = {"status": "UNKNOWN", "contract": None, "generation": None}
    reasons = []
    if reader is None:
        reasons.append("READER_PROVENANCE_MISSING")
    elif not isinstance(reader, dict):
        raise ValueError("Invalid reader provenance")
    elif reader.get("contract") != READER_CONTRACT:
        projected["status"] = "UNSUPPORTED"
        reasons.append("READER_CONTRACT_UNSUPPORTED")
    else:
        generation = reader.get("generation")
        if (reader.get("transportTimestamps") is not False or not isinstance(generation, str)
                or not _SHA256.fullmatch(generation)):
            raise ValueError("Invalid reader configuration")
        projected.update(status="DECLARED", contract=READER_CONTRACT, generation=generation,
                         transportTimestamps=False, observedAt=_time(reader.get("observedAt")).isoformat())
    integrity = {"status": "UNVERIFIED" if reasons or historical is not None else "UNKNOWN",
                 "reasons": reasons or ["INPUT_INTEGRITY_NOT_INDEPENDENTLY_VERIFIED"],
                 "affectedFrom": None}
    if historical is not None:
        if (not isinstance(historical, dict) or historical.get("status") != "UNVERIFIED"
                or historical.get("reason") != "PRIOR_READER_PROVENANCE_UNKNOWN"
                or historical.get("affectedFrom") is not None):
            raise ValueError("Invalid historical integrity")
        end = historical.get("priorObservationUntil")
        integrity.update(reasons=sorted(set(reasons + ["PRIOR_READER_PROVENANCE_UNKNOWN"])),
                         observedAt=_time(historical.get("observedAt")).isoformat(),
                         priorObservationUntil=_time(end).isoformat() if end is not None else None)
    return projected, integrity


def _binding(item):
    binding = item.get("binding")
    if binding is None:
        return None
    if not isinstance(binding, dict):
        raise ValueError("Invalid capture binding")
    for key in ("tenant", "sourceId", "runId"):
        if not isinstance(binding.get(key), str) or not _IDENTIFIER.fullmatch(binding[key]):
            raise ValueError("Invalid capture binding identifier")
    for key in ("indexSha256", "telemetryConfigSha256"):
        if not isinstance(binding.get(key), str) or not _SHA256.fullmatch(binding[key]):
            raise ValueError("Invalid capture binding hash")
    return {"status": "DECLARED", "authentication": "NOT_INDEPENDENTLY_AUTHENTICATED",
            "sourceId": binding["sourceId"],
            "snapshot": {"runId": binding["runId"], "indexSha256": binding["indexSha256"]},
            "telemetryConfigSha256": binding["telemetryConfigSha256"]}


def _failure_reason(module, phase, local_reason):
    """Project only allowlisted capture causes; raw local errors never cross this boundary."""
    if phase != "FAILED":
        return None
    match = _CONTAINER_ABSENT.fullmatch(local_reason) if isinstance(local_reason, str) else None
    if match and match.group(1) == module:
        return "SOURCE_CONTAINER_UNAVAILABLE"
    if local_reason == "RAW_RETENTION_LIMIT: preserve raw files; ingest or archive them before retry":
        return "RAW_RETENTION_LIMIT"
    return "UNCLASSIFIED_FAILURE"


def _retention(item):
    record = item.get("retention")
    unknown = {"status": "UNKNOWN"}
    if not isinstance(record, dict):
        return unknown
    used = record.get("usedBytes")
    limit = record.get("limitBytes")
    warning = record.get("warningRemainingBytes")
    if (type(used) is not int or not 0 <= used <= 2 ** 53 - 1
            or type(limit) is not int or not 1 <= limit <= 8 * 1024 ** 3
            or type(warning) is not int or not 1 <= warning <= 8 * 1024 ** 3):
        return unknown
    try:
        observed = _time(record.get("observedAt"))
    except ValueError:
        return unknown
    remaining = max(0, limit - used)
    status = "AT_LIMIT" if remaining == 0 else "NEAR_LIMIT" if remaining <= warning else "AVAILABLE"
    return {"status": status, "usedBytes": used, "limitBytes": limit, "remainingBytes": remaining,
            "warningRemainingBytes": warning, "observedAt": observed.isoformat()}


class CollectionStatusWorkspace:
    def __init__(self, workspace, status_path=None, *, now=None):
        self.workspace = workspace
        self.status_path = Path(status_path) if status_path is not None else None
        self.now = now or (lambda: datetime.datetime.now(datetime.timezone.utc))

    def __getattr__(self, name):
        return getattr(self.workspace, name)

    def collection_status(self, params):
        if set(params) - {"workspace_generation"}:
            raise ValueError("Unsupported collection status query field")
        generation = params.get("workspace_generation")
        if generation is not None:
            if not hasattr(self.workspace, "pipeline_status") or self.workspace.pipeline_status({}).get("generation") != generation:
                raise VersionMismatch("Workspace generation changed; reload source summary")
        result = {"status": "NOT_CONFIGURED", "modules": [],
                  "limits": {"statusBytes": MAX_STATUS_BYTES, "modules": MAX_MODULES,
                             "staleSeconds": STALE_SECONDS},
                  "limitations": ["Heartbeat freshness does not prove complete request collection.",
                                  "Build linkage is verified separately from collector health."]}
        if self.status_path is None:
            return result
        try:
            path = self.status_path
            if path.is_symlink() or not path.is_file():
                raise ValueError("Capture status unavailable")
            with path.open("rb") as stream:
                raw = stream.read(MAX_STATUS_BYTES + 1)
            if len(raw) > MAX_STATUS_BYTES:
                raise ValueError("Capture status exceeds budget")
            data = json.loads(raw)
            modules = data.get("modules") if isinstance(data, dict) else None
            if (data.get("schema") != "jjamtong.local-log-capture.v1" or not isinstance(modules, dict)
                    or not modules or len(modules) > MAX_MODULES):
                raise ValueError("Invalid capture status")
            projected = []
            for module, item in sorted(modules.items()):
                if not _IDENTIFIER.fullmatch(module) or not isinstance(item, dict):
                    raise ValueError("Invalid capture module")
                heartbeat = _time(item.get("heartbeatAt"))
                age = (self.now() - heartbeat).total_seconds()
                phase = item.get("lastStatus")
                if phase not in ("RUNNING", "FAILED", "CURRENT", "PARTIAL"):
                    raise ValueError("Invalid capture state")
                health = "STALE" if age > STALE_SECONDS else "UNKNOWN" if age < -5 else "FAILED" if phase == "FAILED" else "RECENT"
                cursor = item.get("dockerCursor")
                if cursor is not None:
                    _time(cursor)
                history = item.get("history", [])
                if not isinstance(history, list):
                    raise ValueError("Invalid capture coverage history")
                reasons = []
                if history:
                    reasons.append("HISTORICAL_COVERAGE_UNVERIFIED")
                if health == "STALE":
                    reasons.append("HEARTBEAT_STALE")
                elif health == "UNKNOWN":
                    reasons.append("HEARTBEAT_IN_FUTURE")
                if phase == "FAILED":
                    reasons.append("COLLECTION_ATTEMPT_FAILED")
                elif phase == "PARTIAL":
                    reasons.append("COLLECTION_INPUT_PARTIAL")
                reader, integrity = _integrity(item)
                if integrity["status"] == "UNVERIFIED":
                    reasons.append("HISTORICAL_INPUT_INTEGRITY_UNVERIFIED")
                projected.append({"module": module, "health": health, "lastStatus": phase,
                                  "failureReason": _failure_reason(module, phase, item.get("lastReason")),
                                  "heartbeatAt": heartbeat.isoformat(), "lastConfirmedDockerUntil": cursor,
                                  "coverage": "PARTIAL" if history or phase in ("FAILED", "PARTIAL") or integrity["status"] == "UNVERIFIED" else "UNKNOWN",
                                  "reasons": reasons, "reader": reader, "integrity": integrity,
                                  "source": _binding(item), "retention": _retention(item)})
            healths = {item["health"] for item in projected}
            result.update(status="FAILED" if "FAILED" in healths else "STALE" if "STALE" in healths else "UNKNOWN" if "UNKNOWN" in healths else "RECENT",
                          modules=projected)
        except (OSError, ValueError, TypeError, AttributeError):
            result.update(status="UNAVAILABLE", reasons=["CAPTURE_STATUS_UNAVAILABLE_OR_INVALID"])
        return result
