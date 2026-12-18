#!/usr/bin/env python3
"""Temporary, read-only comparison of trace-integrity report lookup shapes.

This is a bounded experiment, not a storage selection or an operational history
service.  It writes only deterministic synthetic v2 reports below a temporary
directory and emits one aggregate JSON document without report bytes or paths.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

# Permit the documented direct-file CLI as well as ``python -m experiments...``.
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))

from jjamtong.tools.service_analysis.trace_integrity import (
    MAX_REGISTRY_BYTES,
    MAX_REPORTS,
    MAX_REPORT_BYTES,
    TraceIntegrityWorkspace,
    _read_pinned,
    _report,
)


TRACE_ID = "b" * 32
SCOPE = {"tenant": "tenant-lab", "sourceId": "source-lab",
         "snapshot": {"runId": "run-lab", "indexSha256": "a" * 64}}
PAGE_LIMIT_MAX = 32
DEFAULT_PAGE_SIZE = 16
LARGE_COUNT_MIN = MAX_REPORTS + 1
# 512 entries fit the production registry's 64 KiB pinned-read budget.  Keeping
# this explicit makes a future registry-format expansion fail at fixture write
# time rather than advertising a workload the lab cannot construct.
LARGE_COUNT_MAX = 512


class _Runtime:
    """The smallest linked runtime projection required by TraceIntegrityWorkspace."""

    def __init__(self, scope=SCOPE):
        self.scope = scope

    def runtime_trace_bounded(self, _params, max_spans=100):
        return {"availability": "LINKED", "runtimeScope": {
            "tenant": self.scope["tenant"], "sourceId": self.scope["sourceId"]},
            "ref": dict(self.scope["snapshot"]), "trace": {"status": "OBSERVED"},
            "readBudget": max_spans}


def _report_bytes(trace_id=TRACE_ID, scope=SCOPE, generation="candidate"):
    """Produce one valid, deterministic trace-integrity-v2 report byte sequence."""
    def descriptor(generation_value):
        return {"tenant": scope["tenant"], "sourceId": scope["sourceId"],
                "snapshot": dict(scope["snapshot"]), "generation": generation_value,
                "window": {"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T01:00:00Z"},
                "authority": "synthetic-lab"}

    report = {
        "version": "trace-integrity-v2",
        "selection": {"kind": "TRACE_ID", "traceId": trace_id},
        "selectedSpanCounts": {"original": 1, "candidate": 1},
        "limits": {"maxBytes": 1, "maxLineBytes": 1, "maxSpans": 1,
                   "timeoutSeconds": 1, "sampleLimit": 1},
        "result": "MATCHED_INPUTS", "reasons": [],
        "provenance": {"original": descriptor("original"),
                       "candidate": descriptor(generation)},
        "inputs": {side: {"observedBytes": 1, "contentSha256": "c" * 64,
                           "contentComplete": True, "exactDuplicates": 0,
                           "conflictingDuplicates": 0, "reasons": []}
                   for side in ("original", "candidate")},
        "differences": {"missing": [], "added": [], "changed": [],
                        "duplicateCountChanged": [],
                        "counts": {"missing": 0, "added": 0, "changed": 0,
                                   "duplicateCountChanged": 0}},
    }
    raw = json.dumps(report, sort_keys=True, separators=(",", ":")).encode("utf-8")
    # Use the production parser as the schema oracle before writing a fixture.
    _report(raw, hashlib.sha256(raw).hexdigest())
    return raw


def _write_registry(root, name, entries):
    """Write private report files and one registry; return only its internal path."""
    registry_entries = []
    for identifier, raw, digest in entries:
        report_path = root / (identifier + ".json")
        report_path.write_bytes(raw)
        registry_entries.append({"id": identifier, "path": report_path.name, "sha256": digest})
    registry_raw = json.dumps({"schema": "jjamtong.trace-integrity-registry.v1",
                               "reports": registry_entries}, separators=(",", ":")).encode("utf-8")
    if len(registry_raw) > MAX_REGISTRY_BYTES:
        raise ValueError("synthetic registry exceeds the production 64 KiB byte cap")
    registry_path = root / (name + ".json")
    registry_path.write_bytes(registry_raw)
    return registry_path


def _entries(count, prefix="report", trace_id=TRACE_ID, scope=SCOPE):
    entries = []
    for number in range(count):
        # Each report is a separate comparison generation; repeated lookup must
        # not accidentally exercise a fixture that reuses the same generation.
        raw = _report_bytes(trace_id=trace_id, scope=scope,
                            generation=f"{prefix}-generation-{number:04d}")
        entries.append((f"{prefix}-{number:04d}", raw, hashlib.sha256(raw).hexdigest()))
    return entries


def _actual_list(registry_path, trace_id=TRACE_ID, scope=SCOPE):
    result = TraceIntegrityWorkspace(_Runtime(scope), registry_path).trace_integrity({"trace_id": trace_id})
    return {"status": result["status"], "ids": [item["id"] for item in result["reports"]]}


class _IndexedReports:
    """A deliberately small stdlib SQLite index with digest-pinned detail reads."""

    def __init__(self, database_path, registry_path):
        self.database_path = Path(database_path)
        self.registry_path = Path(registry_path)
        self.status = "AVAILABLE"
        self.db = sqlite3.connect(str(self.database_path))
        self.db.execute("CREATE TABLE reports (id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, "
                        "tenant TEXT NOT NULL, source_id TEXT NOT NULL, run_id TEXT NOT NULL, "
                        "index_sha256 TEXT NOT NULL, digest TEXT NOT NULL, report_path TEXT NOT NULL)")
        self.db.execute("CREATE INDEX reports_lookup ON reports "
                        "(trace_id, tenant, source_id, run_id, index_sha256, id)")
        self._build()

    def close(self):
        self.db.close()

    def _build(self):
        """Validate every indexed report with the same pinned read and parser."""
        try:
            config_raw = _read_pinned(self.registry_path, MAX_REGISTRY_BYTES)
            config = json.loads(config_raw.decode("utf-8"))
            if set(config) != {"schema", "reports"} or config["schema"] != "jjamtong.trace-integrity-registry.v1":
                raise ValueError("invalid registry")
            for entry in config["reports"]:
                identifier, digest = entry["id"], entry["sha256"]
                report_path = self.registry_path.parent / entry["path"]
                parsed = _report(_read_pinned(report_path, MAX_REPORT_BYTES), digest)
                provenance = parsed["provenance"]["original"]
                snapshot = provenance["snapshot"]
                self.db.execute("INSERT INTO reports VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                (identifier, parsed["selection"]["traceId"], provenance["tenant"],
                                 provenance["sourceId"], snapshot["runId"], snapshot["indexSha256"],
                                 digest, str(report_path)))
            self.db.commit()
        except (KeyError, TypeError, UnicodeDecodeError, ValueError, sqlite3.Error):
            self.db.rollback()
            self.status = "UNAVAILABLE"

    def list(self, trace_id, scope, limit, after=None):
        if not 1 <= limit <= PAGE_LIMIT_MAX:
            raise ValueError("page limit outside bounded experiment")
        if self.status != "AVAILABLE":
            return {"status": self.status, "ids": [], "next": None}
        query = ("SELECT id FROM reports WHERE trace_id=? AND tenant=? AND source_id=? "
                 "AND run_id=? AND index_sha256=?")
        values = [trace_id, scope["tenant"], scope["sourceId"], scope["snapshot"]["runId"],
                  scope["snapshot"]["indexSha256"]]
        if after is not None:
            query += " AND id>?"
            values.append(after)
        rows = [row[0] for row in self.db.execute(query + " ORDER BY id LIMIT ?", values + [limit + 1])]
        ids = rows[:limit]
        return {"status": "AVAILABLE" if ids else "NOT_FOUND", "ids": ids,
                "next": ids[-1] if len(rows) > limit else None}

    def detail(self, identifier, trace_id, scope):
        """Re-read the private file and re-check its digest after index lookup."""
        if self.status != "AVAILABLE":
            return {"status": self.status}
        row = self.db.execute("SELECT trace_id, tenant, source_id, run_id, index_sha256, digest, report_path "
                              "FROM reports WHERE id=?", (identifier,)).fetchone()
        if row is None:
            return {"status": "NOT_FOUND"}
        expected = (trace_id, scope["tenant"], scope["sourceId"], scope["snapshot"]["runId"],
                    scope["snapshot"]["indexSha256"])
        if tuple(row[:5]) != expected:
            return {"status": "NOT_FOUND"}
        try:
            parsed = _report(_read_pinned(row[6], MAX_REPORT_BYTES), row[5])
            if parsed["selection"]["traceId"] != trace_id:
                raise ValueError("changed report selection")
            return {"status": "AVAILABLE", "id": identifier, "result": parsed["result"]}
        except ValueError:
            return {"status": "UNAVAILABLE"}


def _page_all(index, expected_ids, page_size):
    """Read exactly the expected IDs with finite cursor and count bounds."""
    expected_count = len(expected_ids)
    if not expected_count:
        raise ValueError("page experiment requires at least one expected ID")
    maximum_pages = (expected_count + page_size - 1) // page_size
    collected, after = [], None
    for page_number in range(maximum_pages):
        page = index.list(TRACE_ID, SCOPE, page_size, after)
        ids, next_cursor = page["ids"], page["next"]
        if page["status"] != "AVAILABLE" or not 1 <= len(ids) <= page_size:
            raise AssertionError("bounded page read returned an empty or unavailable page")
        if len(set(ids)) != len(ids) or any(identifier in collected for identifier in ids):
            raise AssertionError("bounded page read repeated an ID")
        collected.extend(ids)
        final_page = page_number + 1 == maximum_pages
        if final_page:
            if next_cursor is not None:
                raise AssertionError("bounded page read advertised progress past the expected count")
        elif next_cursor != ids[-1] or (after is not None and next_cursor <= after):
            raise AssertionError("bounded page read did not make strict cursor progress")
        after = next_cursor
    if collected != expected_ids:
        raise AssertionError("bounded page read did not return the exact expected IDs")
    return {"status": "AVAILABLE", "ids": collected, "pages": maximum_pages}


def _measure(enabled, function):
    if not enabled:
        return None
    started = time.perf_counter_ns()
    function()
    return time.perf_counter_ns() - started


def _reopen_index(database_path, registry_path):
    """Open a persisted experiment index without rebuilding it from report files."""
    reopened = _IndexedReports.__new__(_IndexedReports)
    reopened.database_path = Path(database_path)
    reopened.registry_path = Path(registry_path)
    reopened.status = "AVAILABLE"
    reopened.db = sqlite3.connect(str(reopened.database_path))
    return reopened


def run_experiment(common_count=32, large_counts=(128, 512), page_size=DEFAULT_PAGE_SIZE, measure=False):
    """Run all discriminating cases and return a public aggregate only."""
    if not 1 <= common_count <= MAX_REPORTS:
        raise ValueError("common_count must fit the existing 32-report boundary")
    if not 1 <= page_size <= PAGE_LIMIT_MAX:
        raise ValueError("page_size must be 1..32")
    if (not 1 <= len(large_counts) <= 8 or len(set(large_counts)) != len(large_counts)
            or any(count < LARGE_COUNT_MIN or count > LARGE_COUNT_MAX for count in large_counts)):
        raise ValueError("large counts must be 1..8 distinct values in 33..512; 512 preserves the 64 KiB registry byte cap")
    with tempfile.TemporaryDirectory(prefix="jjamtong-trace-history-") as temporary:
        root = Path(temporary)
        common_entries = _entries(common_count, "common")
        common_ids = [entry[0] for entry in common_entries]
        common_registry = _write_registry(root, "common", common_entries)
        actual_cold_started = time.perf_counter_ns() if measure else None
        actual_workspace = TraceIntegrityWorkspace(_Runtime(), common_registry)
        actual_common_result = actual_workspace.trace_integrity({"trace_id": TRACE_ID})
        actual_common = {"status": actual_common_result["status"],
                         "ids": [item["id"] for item in actual_common_result["reports"]]}
        actual_cold_ns = time.perf_counter_ns() - actual_cold_started if measure else None
        indexed_cold_started = time.perf_counter_ns() if measure else None
        index = _IndexedReports(root / "history.sqlite", common_registry)
        indexed_cold_ns = time.perf_counter_ns() - indexed_cold_started if measure else None
        try:
            indexed_common = _page_all(index, common_ids, page_size)
            if actual_common != {"status": "AVAILABLE", "ids": common_ids}:
                raise AssertionError("existing workspace did not return the expected common IDs")
            actual_warm_ns = _measure(measure, lambda: actual_workspace.trace_integrity({"trace_id": TRACE_ID}))
            indexed_warm_ns = _measure(measure, lambda: _page_all(index, common_ids, page_size))
            detail_ns = _measure(measure, lambda: index.detail(common_ids[0], TRACE_ID, SCOPE))

            wrong_scopes = {
                "tenant": {"tenant": "other-tenant", "sourceId": SCOPE["sourceId"], "snapshot": dict(SCOPE["snapshot"])},
                "source": {"tenant": SCOPE["tenant"], "sourceId": "other-source", "snapshot": dict(SCOPE["snapshot"])},
                "run": {"tenant": SCOPE["tenant"], "sourceId": SCOPE["sourceId"],
                        "snapshot": {"runId": "other-run", "indexSha256": SCOPE["snapshot"]["indexSha256"]}},
                "indexSha256": {"tenant": SCOPE["tenant"], "sourceId": SCOPE["sourceId"],
                                "snapshot": {"runId": SCOPE["snapshot"]["runId"], "indexSha256": "f" * 64}},
            }
            scope_isolation = {
                name: {"existing": _actual_list(common_registry, scope=scope)["status"],
                       "indexedList": index.list(TRACE_ID, scope, page_size)["status"],
                       "indexedDetail": index.detail(common_ids[0], TRACE_ID, scope)["status"]}
                for name, scope in wrong_scopes.items()
            }
            index.close()
            reopened = _reopen_index(root / "history.sqlite", common_registry)
            post_reopen = reopened.detail(common_ids[0], TRACE_ID, SCOPE)
            reopened.close()

            large = {}
            for count in large_counts:
                entries = _entries(count, "large")
                expected_ids = [entry[0] for entry in entries]
                registry = _write_registry(root, "large-" + str(count), entries)
                registry_bytes = registry.stat().st_size
                actual = _actual_list(registry)
                large_index = _IndexedReports(root / ("large-" + str(count) + ".sqlite"), registry)
                indexed = _page_all(large_index, expected_ids, page_size)
                large_index.close()
                large[str(count)] = {"registryBytes": registry_bytes,
                                     "existing": {"status": actual["status"], "count": len(actual["ids"])},
                                     "indexed": {"status": indexed["status"], "count": len(indexed["ids"]),
                                                 "pageLimit": page_size, "pages": indexed["pages"],
                                                 "ids": indexed["ids"]}}

            repeated_entries = _entries(3, "repeat")
            repeated_ids = [entry[0] for entry in repeated_entries]
            repeated_generations = [_report(raw, digest)["provenance"]["candidate"]["generation"]
                                    for _, raw, digest in repeated_entries]
            repeated_registry = _write_registry(root, "repeated", repeated_entries)
            repeated_index = _IndexedReports(root / "repeated.sqlite", repeated_registry)
            repeated = {"existing": _actual_list(repeated_registry),
                        "indexed": _page_all(repeated_index, repeated_ids, page_size),
                        "candidateGenerations": repeated_generations}
            missing = {"existing": _actual_list(repeated_registry, "d" * 32),
                       "indexed": repeated_index.list("d" * 32, SCOPE, page_size)}
            repeated_index.close()

            digest_entries = _entries(1, "digest")
            digest_id, digest_raw, _ = digest_entries[0]
            digest_registry = _write_registry(root, "digest", digest_entries)
            existing_snapshot = TraceIntegrityWorkspace(_Runtime(), digest_registry)
            digest_index = _IndexedReports(root / "digest.sqlite", digest_registry)
            before_mutation = digest_index.detail(digest_id, TRACE_ID, SCOPE)
            digest_index.close()
            if before_mutation["status"] != "AVAILABLE":
                raise AssertionError("digest fixture was not readable before mutation")
            # This mutation happens after both readers have built their snapshots.
            (root / (digest_id + ".json")).write_bytes(digest_raw + b" ")
            snapshot_after_mutation = existing_snapshot.trace_integrity({"trace_id": TRACE_ID})["status"]
            reopened_digest_index = _reopen_index(root / "digest.sqlite", digest_registry)
            digest_after_reopen = reopened_digest_index.detail(digest_id, TRACE_ID, SCOPE)
            reopened_digest_index.close()

            # Fresh readers must reject the already-corrupted input at startup.
            fresh_index = _IndexedReports(root / "digest-fresh.sqlite", digest_registry)
            startup_digest = {"existing": _actual_list(digest_registry)["status"],
                              "indexed": fresh_index.list(TRACE_ID, SCOPE, page_size)["status"]}
            fresh_index.close()

            # A valid checksum cannot legitimize mismatched input provenance.
            mismatched_report = json.loads(digest_raw)
            mismatched_report["provenance"]["candidate"]["sourceId"] = "other-source"
            mismatched_raw = json.dumps(mismatched_report).encode("utf-8")
            mismatch_entry = ("scope-mismatch", mismatched_raw, hashlib.sha256(mismatched_raw).hexdigest())
            mismatch_registry = _write_registry(root, "scope-mismatch", [mismatch_entry])
            mismatch_index = _IndexedReports(root / "scope-mismatch.sqlite", mismatch_registry)
            provenance_mismatch = {"existing": _actual_list(mismatch_registry)["status"],
                                   "indexed": mismatch_index.list(TRACE_ID, SCOPE, page_size)["status"]}
            mismatch_index.close()
        finally:
            try:
                index.close()
            except sqlite3.Error:
                pass

    checks = {
        "commonExactEquality": actual_common == {"status": "AVAILABLE", "ids": common_ids} and indexed_common["ids"] == common_ids,
        "postReopenDigestRead": post_reopen == {"status": "AVAILABLE", "id": common_ids[0], "result": "MATCHED_INPUTS"},
        "largeExistingUnavailable": all(item["existing"]["status"] == "UNAVAILABLE" for item in large.values()),
        "largePagingExactAndBounded": all(item["indexed"]["ids"] == [f"large-{number:04d}" for number in range(int(count))]
                                           and item["indexed"]["pageLimit"] <= PAGE_LIMIT_MAX
                                           and item["indexed"]["pages"] == (int(count) + page_size - 1) // page_size
                                           and item["registryBytes"] <= MAX_REGISTRY_BYTES
                                           for count, item in large.items()),
        "wrongScopeHiddenFromListAndDetail": all(case == {"existing": "NOT_FOUND", "indexedList": "NOT_FOUND", "indexedDetail": "NOT_FOUND"}
                                                  for case in scope_isolation.values()),
        "sameScopeRepeatedStableOrder": repeated["existing"]["ids"] == repeated["indexed"]["ids"] == repeated_ids,
        "repeatedGenerationsDistinct": len(set(repeated_generations)) == len(repeated_generations),
        "missingHidden": missing["existing"]["status"] == "NOT_FOUND" and missing["indexed"]["status"] == "NOT_FOUND",
        "startupDigestRejected": startup_digest == {"existing": "UNAVAILABLE", "indexed": "UNAVAILABLE"},
        "asymmetricProvenanceRejected": provenance_mismatch == {"existing": "UNAVAILABLE", "indexed": "UNAVAILABLE"},
        "reopenedIndexedDigestRejected": digest_after_reopen == {"status": "UNAVAILABLE"},
        "existingSnapshotSemanticsReported": snapshot_after_mutation == "AVAILABLE",
    }
    if not all(checks.values()):
        raise AssertionError("trace integrity history experiment check failed")
    timings = {"enabled": measure, "sampleSize": 1 if measure else 0,
               "coldValidationAndBuildNs": {"existingWorkspace": actual_cold_ns,
                                              "sqliteIndex": indexed_cold_ns},
               "warmExactIdLookupNs": {"requestedIds": common_count,
                                        "existingWorkspace": actual_warm_ns,
                                        "sqliteIndexPaged": indexed_warm_ns},
               "indexedDetailRereadNs": detail_ns}
    return {"schema": "jjamtong.trace-integrity-history-lab.v1", "mode": "EXPERIMENT_ONLY",
            "storage": "temporary-directory-only", "automaticAdoption": False,
            "publicOutput": "aggregate-only-no-report-bytes-or-paths",
            "limits": {"existingWorkspaceReportLimit": MAX_REPORTS,
                       "registryByteCap": MAX_REGISTRY_BYTES,
                       "largeCountRange": [LARGE_COUNT_MIN, LARGE_COUNT_MAX],
                       "pageSizeRange": [1, PAGE_LIMIT_MAX]},
            "workloads": {"common": common_count, "large": list(large_counts), "pageSize": page_size},
            "common": {"existing": actual_common, "indexed": indexed_common},
            "large": large, "cases": {"wrongScope": scope_isolation,
                                           "sameScopeRepeated": repeated, "missing": missing,
                                           "startupDigestMismatch": startup_digest,
                                           "asymmetricProvenance": provenance_mismatch,
                                           "digestAfterBuildAndReopen": {
                                               "existingSnapshotQueryAfterMutation": snapshot_after_mutation,
                                               "reopenedIndexedDetail": digest_after_reopen}},
            "checks": checks,
            "measurements": timings,
            "limitations": ["SQLite is an experiment only; it is not selected or operational.",
                            "The existing workspace retains parsed reports in memory; its AVAILABLE result after file mutation is snapshot semantics, not a fresh digest read.",
                            "Synthetic reports test metadata lookup and digest-pinned rereads, not runtime retention.",
                            "No raw report bytes, capture data, or filesystem paths are emitted."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-count", type=int, default=32)
    parser.add_argument("--large-counts", default="128,512", help="comma-separated 33..512 entry workloads (64 KiB registry cap)")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument("--measure", action="store_true", help="include one non-comparative sample per timing phase")
    args = parser.parse_args(argv)
    try:
        large_counts = tuple(int(value) for value in args.large_counts.split(",") if value)
    except ValueError as error:
        parser.error("--large-counts must be comma-separated integers")
        raise error  # pragma: no cover
    if not large_counts:
        parser.error("--large-counts cannot be empty")
    try:
        result = run_experiment(args.common_count, large_counts, args.page_size, args.measure)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
