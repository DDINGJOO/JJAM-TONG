"""Immutable, loopback-only transport for pinned service-history snapshots."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import unquote_to_bytes

from jjamtong.tools.service_analysis.catalog import CatalogSnapshot
from jjamtong.tools.service_analysis.history import AnalysisSnapshot, HistorySnapshot, ServiceHistoryReader
from jjamtong.tools.service_analysis.history_public import PROFILE, PublicHistoryReader
from jjamtong.tools.service_analysis.history_http import HistoryHttpBoundary, HostLocalScope

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_MANIFEST_CAP = 65_536
_SNAPSHOT_CAP = 4 * 1024 * 1024
_MANIFEST_SCHEMA = "jjamtong.local-history-http-manifest.v1"
_REQUIRED = frozenset(("authorizationContextRef", "catalogSnapshot.snapshotId", "catalogSnapshot.digestSha256", "catalogSnapshot.tenantId", "historySnapshot.snapshotId", "historySnapshot.digestSha256", "historySnapshot.tenantId", "analysisSnapshot.snapshotId", "analysisSnapshot.digestSha256", "analysisSnapshot.tenantId"))
_OPTIONAL = frozenset(("pageSize", "sort", "cursor", "filter"))
_PATHS = ((re.compile(r"^/api/history/changes/([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})/builds$"), "change-builds"),
          (re.compile(r"^/api/history/builds/([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})/analyses$"), "build-analyses"),
          (re.compile(r"^/api/history/traces/([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})$"), "trace"))


_PUBLIC_PATHS = ((re.compile(r"^/api/history/(services)$"), "services"),
                 (re.compile(r"^/api/history/services/([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})/changes$"), "service-changes"),
                 (re.compile(r"^/api/history/analyses/([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})/entries$"), "analysis-entries"))


class HistoryTransportError(ValueError):
    """Stable startup code; callers must not expose local input details."""


def _fail(code):
    raise HistoryTransportError(code)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail("INVALID_HISTORY_HTTP_MANIFEST")
        result[key] = value
    return result


def _json(raw, code):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=lambda _v: _fail(code))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, HistoryTransportError):
        _fail(code)


def _identity(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _safe_relative(value):
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value or value.startswith("/") or re.match(r"^[A-Za-z]:", value) or value.startswith("//"):
        return False
    bits = value.split("/")
    return all(bit and bit not in (".", "..") for bit in bits)


def _same(before, after, size):
    return (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) and before.st_size == size


def _read_fd(parent_fd, name, cap):
    if not hasattr(os, "O_NONBLOCK"):
        _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")
    try:
        # Opening a FIFO read-only blocks before fstat can reject it.  Keep the
        # descriptor nonblocking until its kind has been established.
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent_fd)
    except (OSError, AttributeError, NotImplementedError):
        _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")
    try:
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= cap:
                _fail("INVALID_HISTORY_HTTP_FILE")
            chunks, remaining = [], cap + 1
            while remaining:
                chunk = os.read(fd, remaining)
                if not chunk:
                    break
                chunks.append(chunk); remaining -= len(chunk)
            raw = b"".join(chunks)
            after = os.fstat(fd)
            try:
                named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except OSError:
                _fail("INVALID_HISTORY_HTTP_FILE")
            if len(raw) != before.st_size or len(raw) > cap or not _same(before, after, len(raw)) or (named.st_dev, named.st_ino) != (before.st_dev, before.st_ino):
                _fail("INVALID_HISTORY_HTTP_FILE")
            return raw
        except (AttributeError, NotImplementedError, OSError):
            _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")
    finally:
        os.close(fd)


def _manifest_parent(path):
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")
    absolute = os.path.abspath(os.fspath(path))
    if not os.path.isabs(absolute):
        _fail("INVALID_HISTORY_HTTP_MANIFEST")
    pieces = Path(absolute).parts
    try:
        fd = os.open(os.path.sep, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (OSError, AttributeError, NotImplementedError):
        _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")
    try:
        for part in pieces[1:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = next_fd
        return fd, pieces[-1]
    except (OSError, AttributeError, NotImplementedError):
        os.close(fd); _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")


def _read_relative(parent_fd, relative):
    if not _safe_relative(relative):
        _fail("INVALID_HISTORY_HTTP_PATH")
    bits = relative.split("/")
    try:
        fd = os.dup(parent_fd)
    except (OSError, AttributeError, NotImplementedError):
        _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")
    try:
        for part in bits[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = next_fd
        return _read_fd(fd, bits[-1], _SNAPSHOT_CAP)
    except (OSError, AttributeError, NotImplementedError):
        _fail("UNSUPPORTED_LOCAL_HISTORY_FILES")
    finally:
        os.close(fd)


def _status(status):
    return isinstance(status, Mapping) and set(status) == {"state", "reasons"} and isinstance(status.get("state"), str) and isinstance(status.get("reasons"), list) and len(status["reasons"]) <= 32 and all(isinstance(reason, str) and _CODE.fullmatch(reason) for reason in status["reasons"])


def _closed(record, fields):
    return isinstance(record, Mapping) and set(record) == fields and _status(record.get("status"))


def _validate_public_records(history_raw, analysis_raw):
    history = _json(history_raw, "UNSUPPORTED_HISTORY_HTTP_RECORD")
    analysis = _json(analysis_raw, "UNSUPPORTED_HISTORY_HTTP_RECORD")
    try:
        for change in history["changes"]:
            if not isinstance(change, Mapping) or not _status(change.get("status")):
                _fail("UNSUPPORTED_HISTORY_HTTP_RECORD")
        for build in history["builds"]:
            if not _closed(build, {"buildId", "changeId", "repositoryId", "artifacts", "status"}) or not isinstance(build["artifacts"], list):
                _fail("UNSUPPORTED_HISTORY_HTTP_RECORD")
            for artifact in build["artifacts"]:
                if not _closed(artifact, {"artifactId", "sha256", "status"}): _fail("UNSUPPORTED_HISTORY_HTTP_RECORD")
        for trace in history["traces"]:
            if not _closed(trace, {"traceRef", "buildId", "analysisRunId", "indexSha256", "status"}): _fail("UNSUPPORTED_HISTORY_HTTP_RECORD")
        for item in analysis["analyses"]:
            if not _closed(item, {"analysisRunId", "buildId", "indexSha256", "status"}): _fail("UNSUPPORTED_HISTORY_HTTP_RECORD")
    except (KeyError, TypeError):
        _fail("UNSUPPORTED_HISTORY_HTTP_RECORD")


def load_history_transport(manifest_path, *, clock=time.monotonic):
    """Return the immutable boundary selected only by an explicit manifest."""
    parent_fd, manifest_name = _manifest_parent(manifest_path)
    try:
        manifest_raw = _read_fd(parent_fd, manifest_name, _MANIFEST_CAP)
        manifest = _json(manifest_raw, "INVALID_HISTORY_HTTP_MANIFEST")
        public = isinstance(manifest, Mapping) and manifest.get("profile") == PROFILE
        keys = {"schema", "scope", "snapshots"} | ({"profile"} if public else set())
        if not isinstance(manifest, Mapping) or set(manifest) != keys or manifest.get("schema") != _MANIFEST_SCHEMA:
            _fail("INVALID_HISTORY_HTTP_MANIFEST")
        scope, snapshots = manifest["scope"], manifest["snapshots"]
        if not isinstance(scope, Mapping) or set(scope) != {"tenantId", "authorizationContextRef"} or not all(_identity(scope.get(key)) for key in scope):
            _fail("INVALID_HISTORY_HTTP_MANIFEST")
        if not isinstance(snapshots, Mapping) or set(snapshots) != {"catalog", "history", "analysis"}:
            _fail("INVALID_HISTORY_HTTP_MANIFEST")
        raw = {}
        for name in ("catalog", "history", "analysis"):
            ref = snapshots[name]
            if not isinstance(ref, Mapping) or set(ref) != {"path", "snapshotId", "sha256"} or not _safe_relative(ref.get("path")) or not _identity(ref.get("snapshotId")) or not isinstance(ref.get("sha256"), str) or not _SHA.fullmatch(ref["sha256"]):
                _fail("INVALID_HISTORY_HTTP_MANIFEST")
            raw[name] = _read_relative(parent_fd, ref["path"])
        if public:
            for key in ("history", "analysis"):
                _json(raw[key], "UNSUPPORTED_HISTORY_PUBLIC_EXTENSION")
        else:
            _validate_public_records(raw["history"], raw["analysis"])
        tenant = scope["tenantId"]
        try:
            catalog = CatalogSnapshot(raw["catalog"], snapshots["catalog"]["snapshotId"], snapshots["catalog"]["sha256"], tenant)
            history = HistorySnapshot(raw["history"], snapshots["history"]["snapshotId"], snapshots["history"]["sha256"], tenant)
            analysis = AnalysisSnapshot(raw["analysis"], snapshots["analysis"]["snapshotId"], snapshots["analysis"]["sha256"], tenant)
            reader = (PublicHistoryReader if public else ServiceHistoryReader)(catalog, history, analysis)
            scope = HostLocalScope(tenant, scope["authorizationContextRef"])
        except HistoryTransportError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            _fail("UNSUPPORTED_HISTORY_PUBLIC_EXTENSION" if public else "INVALID_HISTORY_HTTP_CONFIGURATION")
        return HistoryHttpBoundary(reader, scope, clock=clock)
    finally:
        os.close(parent_fd)


def _transport_error(code):
    return 400, {"error": code, "message": "Invalid local history request."}


class HistoryRouteAdapter:
    """Raw origin-form history hook for :class:`WorkspaceServer`."""
    def __init__(self, boundary, *, browse=False):
        self.boundary = boundary
        self.paths = _PATHS + (_PUBLIC_PATHS if boundary.public_profile else ())
        self.browse = browse and boundary.public_profile == PROFILE

    def __call__(self, target):
        if not isinstance(target, str) or not target.startswith("/api/history"):
            return None
        if not target.isascii() or len(target) > 8192 or "#" in target or "\\" in target or target.count("?") > 1:
            return _transport_error("INVALID_HISTORY_TRANSPORT")
        if self.browse and target == "/api/history/context":
            return 200, self.boundary.browser_context()
        path, sep, query = target.partition("?")
        if not sep: query = ""
        matched = next(((match, endpoint) for pattern, endpoint in self.paths if (match := pattern.fullmatch(path))), None)
        if matched is None:
            if path.startswith(("/api/history/changes/", "/api/history/builds/", "/api/history/traces/")):
                return _transport_error("INVALID_HISTORY_TRANSPORT")
            return (404, {"error": "NOT_FOUND", "message": "History route not found."})
        try:
            request = self._request(query)
        except HistoryTransportError:
            return _transport_error("INVALID_HISTORY_TRANSPORT")
        return 200, self.boundary.query(matched[1], matched[0].group(1), request)

    def _decode(self, value):
        if len(value) > 2048 or re.search(r"%(?![0-9A-Fa-f]{2})", value): _fail("INVALID_HISTORY_TRANSPORT")
        try: decoded = unquote_to_bytes(value.replace("+", " ")).decode("utf-8", "strict")
        except UnicodeDecodeError: _fail("INVALID_HISTORY_TRANSPORT")
        if len(decoded) > 2048 or any(ord(c) < 32 or c == "\x7f" for c in decoded): _fail("INVALID_HISTORY_TRANSPORT")
        return decoded

    def _request(self, query):
        fields = {}
        if not query: _fail("INVALID_HISTORY_TRANSPORT")
        parts = query.split("&")
        if len(parts) > 15: _fail("INVALID_HISTORY_TRANSPORT")
        for part in parts:
            if not part or "=" not in part: _fail("INVALID_HISTORY_TRANSPORT")
            key, value = part.split("=", 1)
            if len(key) > 64: _fail("INVALID_HISTORY_TRANSPORT")
            key, value = self._decode(key), self._decode(value)
            if not key or not value or key in fields or key not in _REQUIRED | _OPTIONAL: _fail("INVALID_HISTORY_TRANSPORT")
            fields[key] = value
        if not _REQUIRED <= fields.keys(): _fail("INVALID_HISTORY_TRANSPORT")
        for key in ("authorizationContextRef", "catalogSnapshot.snapshotId", "catalogSnapshot.tenantId", "historySnapshot.snapshotId", "historySnapshot.tenantId", "analysisSnapshot.snapshotId", "analysisSnapshot.tenantId"):
            if not _identity(fields[key]): _fail("INVALID_HISTORY_TRANSPORT")
        for key in ("catalogSnapshot.digestSha256", "historySnapshot.digestSha256", "analysisSnapshot.digestSha256"):
            if not _SHA.fullmatch(fields[key]): _fail("INVALID_HISTORY_TRANSPORT")
        result = {"authorizationContextRef": fields["authorizationContextRef"], "selection": {}}
        for prefix in ("catalogSnapshot", "historySnapshot", "analysisSnapshot"):
            result["selection"][prefix] = {"snapshotId": fields[prefix + ".snapshotId"], "digestSha256": fields[prefix + ".digestSha256"], "tenantId": fields[prefix + ".tenantId"]}
        if "pageSize" in fields:
            if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8}|-[1-9][0-9]{0,8})", fields["pageSize"]): _fail("INVALID_HISTORY_TRANSPORT")
            result["pageSize"] = int(fields["pageSize"])
        if "sort" in fields: result["sort"] = fields["sort"]
        if "cursor" in fields: result["cursor"] = fields["cursor"]
        if "filter" in fields:
            value = _json(fields["filter"].encode("utf-8"), "INVALID_HISTORY_TRANSPORT")
            if not isinstance(value, dict): _fail("INVALID_HISTORY_TRANSPORT")
            result["filter"] = value
        return result
