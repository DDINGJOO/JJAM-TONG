"""Local immutable reader for explicitly pinned service-history snapshots.

This is deliberately a reader, not a GitHub adapter or an HTTP authorization
layer.  Callers supply exact catalog, history, and analysis bytes and hashes.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from types import MappingProxyType

from .catalog import CatalogSnapshot

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_STATES = frozenset(("AVAILABLE", "NOT_COLLECTED", "MISSING", "PARTIAL", "STALE", "UNRESOLVED", "AUTHORIZATION_RESTRICTED", "HIDDEN_BY_VIEW", "TRUNCATED"))
_MAX_BYTES = 4 * 1024 * 1024


def _fail(code: str):
    raise ValueError(code)


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(child) for key, child in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(child) for child in value)
    return value


def _copy(value):
    if isinstance(value, Mapping):
        return {key: _copy(child) for key, child in value.items()}
    if isinstance(value, tuple):
        return [_copy(child) for child in value]
    return value


def _id(value, code="INVALID_HISTORY_ID"):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        _fail(code)
    return value


def _status(value):
    if not isinstance(value, Mapping) or set(value) != {"state", "reasons"} or value.get("state") not in _STATES or not isinstance(value["reasons"], (list, tuple)) or any(not isinstance(reason, str) for reason in value["reasons"]):
        _fail("INVALID_HISTORY_STATUS")
    return value


def _payload(raw, schema, snapshot_id, digest_sha256, tenant_id):
    if not isinstance(raw, bytes) or not raw or len(raw) > _MAX_BYTES:
        _fail("INVALID_HISTORY_PAYLOAD")
    if not isinstance(digest_sha256, str) or not _DIGEST.fullmatch(digest_sha256) or hashlib.sha256(raw).hexdigest() != digest_sha256:
        _fail("HISTORY_DIGEST_MISMATCH")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        _fail("INVALID_HISTORY_JSON")
    if not isinstance(value, dict) or value.get("schema") != schema or value.get("snapshotId") != snapshot_id or value.get("tenantId") != tenant_id:
        _fail("HISTORY_SNAPSHOT_MISMATCH")
    _id(snapshot_id); _id(tenant_id); _status(value.get("status"))
    if not isinstance(value.get("provenance"), dict):
        _fail("INVALID_HISTORY_PROVENANCE")
    return value


class _Snapshot:
    schema = None

    def __init__(self, raw, snapshot_id, digest_sha256, tenant_id):
        value = _payload(raw, self.schema, snapshot_id, digest_sha256, tenant_id)
        self._value = _freeze(value)
        self._identity = MappingProxyType({"snapshotId": snapshot_id, "digestSha256": digest_sha256, "tenantId": tenant_id})

    def identity(self):
        return _copy(self._identity)

    @property
    def status(self):
        return self._value["status"]


class HistorySnapshot(_Snapshot):
    schema = "jjamtong.service-history-reader.v1"

    def __init__(self, raw, snapshot_id, digest_sha256, tenant_id):
        super().__init__(raw, snapshot_id, digest_sha256, tenant_id)
        value = self._value
        if not all(isinstance(value.get(key), tuple) for key in ("changes", "builds", "traces")):
            _fail("INVALID_HISTORY_COLLECTION")
        self.changes = self._index(value["changes"], "changeId")
        self.builds = self._index(value["builds"], "buildId")
        self.traces = self._index(value["traces"], "traceRef")
        for change in self.changes.values():
            _id(change.get("repositoryId")); _status(change.get("status"))
        for build in self.builds.values():
            _id(build.get("changeId")); _id(build.get("repositoryId")); _status(build.get("status"))
            if build["changeId"] not in self.changes or build["repositoryId"] != self.changes[build["changeId"]]["repositoryId"]:
                _fail("INVALID_BUILD_CHANGE_PARENT")
            if not isinstance(build.get("artifacts"), tuple) or not build["artifacts"]:
                _fail("INVALID_BUILD_ARTIFACTS")
            for artifact in build["artifacts"]:
                _id(artifact.get("artifactId")); _status(artifact.get("status"))
                if not _DIGEST.fullmatch(artifact.get("sha256", "")):
                    _fail("INVALID_ARTIFACT_DIGEST")
        for trace in self.traces.values():
            _id(trace.get("buildId")); _id(trace.get("analysisRunId")); _status(trace.get("status"))
            if not _DIGEST.fullmatch(trace.get("indexSha256", "")):
                _fail("INVALID_TRACE_INDEX_DIGEST")

    @staticmethod
    def _index(records, key):
        result = {}
        for record in records:
            if not isinstance(record, Mapping): _fail("INVALID_HISTORY_RECORD")
            identifier = _id(record.get(key))
            if identifier in result: _fail("DUPLICATE_HISTORY_ID")
            result[identifier] = record
        return MappingProxyType(result)


class AnalysisSnapshot(_Snapshot):
    schema = "jjamtong.analysis-reader.v1"

    def __init__(self, raw, snapshot_id, digest_sha256, tenant_id):
        super().__init__(raw, snapshot_id, digest_sha256, tenant_id)
        records = self._value.get("analyses")
        if not isinstance(records, tuple): _fail("INVALID_ANALYSIS_COLLECTION")
        self.analyses = HistorySnapshot._index(records, "analysisRunId")
        for analysis in self.analyses.values():
            _id(analysis.get("buildId")); _status(analysis.get("status"))
            if not _DIGEST.fullmatch(analysis.get("indexSha256", "")):
                _fail("INVALID_ANALYSIS_INDEX_DIGEST")


class ServiceHistoryReader:
    """Joins only exact IDs inside three caller-pinned immutable snapshots."""

    def __init__(self, catalog: CatalogSnapshot, history: HistorySnapshot, analysis: AnalysisSnapshot):
        if not isinstance(catalog, CatalogSnapshot) or not isinstance(history, HistorySnapshot) or not isinstance(analysis, AnalysisSnapshot):
            _fail("INVALID_HISTORY_SNAPSHOT")
        identities = (catalog.identity(), history.identity(), analysis.identity())
        if len({identity["tenantId"] for identity in identities}) != 1:
            _fail("HISTORY_TENANT_MISMATCH")
        self.catalog, self.history, self.analysis = catalog, history, analysis

    def selection(self):
        return {"catalogSnapshot": self.catalog.identity(), "historySnapshot": self.history.identity(), "analysisSnapshot": self.analysis.identity()}

    @staticmethod
    def _restricted(*records):
        return any(record is not None and record.get("status", record)["state"] == "AUTHORIZATION_RESTRICTED" for record in records)

    def _collection_restricted(self, include_analysis=False):
        records = (self.catalog.status, self.history.status)
        if include_analysis:
            records += (self.analysis.status,)
        return self._restricted(*records)

    @staticmethod
    def _build_records(builds):
        return tuple(build for build in builds) + tuple(artifact for build in builds for artifact in build["artifacts"])

    def builds_for_change(self, change_id):
        _id(change_id)
        if self._collection_restricted():
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        change = self.history.changes.get(change_id)
        if change is None:
            return self._response([], "MISSING", ["CHANGE_NOT_FOUND"])
        repository = self.catalog.repositories.get(change["repositoryId"])
        builds = [build for build in self.history.builds.values() if build["changeId"] == change_id]
        if self._restricted(change, repository, *self._build_records(builds)):
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        if repository is None:
            return self._response([], "UNRESOLVED", ["CATALOG_REPOSITORY_NOT_FOUND"])
        return self._response(sorted((_copy(build) for build in builds), key=lambda item: item["buildId"]), change["status"]["state"], list(change["status"]["reasons"]))

    def analyses_for_build(self, build_id):
        _id(build_id)
        if self._collection_restricted(include_analysis=True):
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        build = self.history.builds.get(build_id)
        if build is None:
            return self._response([], "MISSING", ["BUILD_NOT_FOUND"])
        change = self.history.changes[build["changeId"]]
        repository = self.catalog.repositories.get(build["repositoryId"])
        items = [analysis for analysis in self.analysis.analyses.values() if analysis["buildId"] == build_id]
        if self._restricted(build, change, repository, *build["artifacts"], *items):
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        if build["status"]["state"] != "AVAILABLE":
            return self._response([], build["status"]["state"], list(build["status"]["reasons"]))
        return self._response(sorted((_copy(item) for item in items), key=lambda item: item["analysisRunId"]), "AVAILABLE", [])

    def trace(self, trace_ref):
        _id(trace_ref)
        if self._collection_restricted(include_analysis=True):
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        trace = self.history.traces.get(trace_ref)
        if trace is None:
            return self._response([], "MISSING", ["TRACE_NOT_FOUND"])
        build = self.history.builds.get(trace["buildId"])
        analysis = self.analysis.analyses.get(trace["analysisRunId"])
        related = [trace, build, analysis]
        if build is not None:
            related.extend((self.history.changes[build["changeId"]], self.catalog.repositories.get(build["repositoryId"])))
            related.extend(build["artifacts"])
        if self._restricted(*related):
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        if build is None or analysis is None or analysis["buildId"] != trace["buildId"] or analysis["indexSha256"] != trace["indexSha256"]:
            return self._response([], "UNRESOLVED", ["BUILD_OR_ANALYSIS_MISMATCH"])
        if build["status"]["state"] != "AVAILABLE":
            return self._response([], build["status"]["state"], list(build["status"]["reasons"]))
        return self._response([_copy(trace)], trace["status"]["state"], list(trace["status"]["reasons"]))

    def _response(self, items, state, reasons):
        if state == "AUTHORIZATION_RESTRICTED":
            items, reasons = [], ["AUTHORIZATION_RESTRICTED"]
        return {"selection": self.selection(), "status": {"state": state, "reasons": reasons}, "items": items}
