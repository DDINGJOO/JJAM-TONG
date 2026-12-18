"""Bounded local history-query boundary; this is not an HTTP server or auth system.

The host must inject an exact local scope before this adapter can return a
successful reader result.  Request supplied authorization references merely
select that injected scope; they never create one.  Cursor state stays in the
host process and tokens deliberately contain no serialized selection data.
"""
from __future__ import annotations

import secrets
import re
import json
import hmac
import hashlib
from copy import deepcopy
from collections import OrderedDict
from collections.abc import Callable, Mapping
from threading import RLock

from .history import ServiceHistoryReader

_MAX_PAGE_SIZE = 100
_ENDPOINTS = frozenset(("change-builds", "build-analyses", "trace"))
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_CURSOR_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{24}$")
_CURSOR_OFFSET = re.compile(r"^[1-9][0-9]{0,19}$")
_CURSOR_TAG = re.compile(r"^[0-9a-f]{24}$")


def _failure(code: str) -> dict:
    return {
        "selection": None,
        "status": {"state": "UNRESOLVED", "reasons": [code]},
        "items": [],
        "page": {"pageSize": None, "truncated": False},
        "provenance": {"origin": "local-history-http-boundary"},
    }


class HostLocalScope:
    """A scope created by the local host, rather than from a client request."""

    def __init__(self, tenant_id: str, authorization_context_ref: str):
        if not isinstance(tenant_id, str) or not tenant_id or not isinstance(authorization_context_ref, str) or not authorization_context_ref:
            raise ValueError("INVALID_HOST_SCOPE")
        self.tenant_id = tenant_id
        self.authorization_context_ref = authorization_context_ref


class HistoryHttpBoundary:
    """Maps fixed reader calls to scope-bound, in-memory opaque pages.

    The retained-cursor limit bounds sessions, not each continuation string.
    A session retains one immutable result and produces signed offset tokens.
    """

    def __init__(
        self,
        reader: ServiceHistoryReader,
        host_scope: HostLocalScope | None,
        *,
        clock: Callable[[], float],
        cursor_ttl_seconds: int = 60,
        max_retained_cursors: int = 128,
        max_retained_bytes: int = 1_048_576,
    ):
        if not isinstance(reader, ServiceHistoryReader):
            raise ValueError("INVALID_HISTORY_READER")
        if host_scope is not None and not isinstance(host_scope, HostLocalScope):
            raise ValueError("INVALID_HOST_SCOPE")
        if not isinstance(cursor_ttl_seconds, int) or cursor_ttl_seconds < 1:
            raise ValueError("INVALID_CURSOR_TTL")
        if not isinstance(max_retained_cursors, int) or isinstance(max_retained_cursors, bool) or max_retained_cursors < 1:
            raise ValueError("INVALID_CURSOR_RETENTION")
        if not isinstance(max_retained_bytes, int) or isinstance(max_retained_bytes, bool) or max_retained_bytes < 1:
            raise ValueError("INVALID_CURSOR_RETENTION")
        self._reader = reader
        self._endpoints = _ENDPOINTS
        if getattr(reader, "public_profile", None):
            self._endpoints = _ENDPOINTS | {"services", "service-changes", "analysis-entries"}
        self._scope = host_scope
        self._clock = clock
        self._ttl = cursor_ttl_seconds
        self._max_retained_cursors = max_retained_cursors
        self._max_retained_bytes = max_retained_bytes
        self._sessions: dict[str, dict] = {}
        self._retained_bytes = 0
        self._expired_sessions: OrderedDict[str, None] = OrderedDict()
        self._token_key = secrets.token_bytes(32)
        self._lock = RLock()

    @property
    def public_profile(self):
        return getattr(self._reader, "public_profile", None)

    def browser_context(self):
        """Non-secret selectors for the explicitly enabled single-operator view."""
        failure = self._scope_failure()
        if failure or not self.public_profile:
            return failure or _failure("UNSUPPORTED_HISTORY_PROFILE")
        selection = self._reader.selection()
        pin = hashlib.sha256(json.dumps([selection, self._scope.authorization_context_ref], sort_keys=True).encode()).hexdigest()
        return {"profile": self.public_profile, "selection": selection, "pin": pin,
                "authorizationContextRef": self._scope.authorization_context_ref}

    def query(self, endpoint: str, resource_id: str, request: Mapping) -> dict:
        """Return a page or a controlled failure without reflecting request data."""
        with self._lock:
            self._purge_expired()
            if not isinstance(request, Mapping) or not isinstance(endpoint, str) or endpoint not in self._endpoints or not isinstance(resource_id, str) or not _OPAQUE_ID.fullmatch(resource_id) or (endpoint == "services" and resource_id != "services"):
                return _failure("INVALID_HISTORY_REQUEST")
            scope_failure = self._scope_failure()
            if scope_failure is not None:
                return scope_failure
            if request.get("authorizationContextRef") != self._scope.authorization_context_ref:
                return _failure("AUTHORIZATION_RESTRICTED")
            normalized = self._normalize(endpoint, resource_id, request)
            if normalized is None:
                return _failure("INVALID_HISTORY_QUERY")
            cursor = request.get("cursor")
            if cursor is not None:
                return self._resume(cursor, normalized)
            result = self._read(endpoint, resource_id)
            return self._page(result, normalized, 0)

    def safe_deep_link(self, endpoint: str, resource_id: str, selection: Mapping) -> dict:
        """Build only a relative link after an exact snapshot identity check."""
        if not isinstance(endpoint, str) or endpoint not in self._endpoints or not isinstance(resource_id, str) or not _OPAQUE_ID.fullmatch(resource_id) or (endpoint == "services" and resource_id != "services") or not self._selection_matches(selection):
            return _failure("INVALID_DEEP_LINK")
        scope_failure = self._scope_failure()
        if scope_failure is not None:
            return scope_failure
        result = self._read(endpoint, resource_id)
        if result["status"]["state"] != "AVAILABLE":
            return deepcopy(result)
        return {"status": {"state": "AVAILABLE", "reasons": []}, "deepLink": f"/history/{endpoint}/{resource_id}"}

    def _scope_failure(self) -> dict | None:
        if self._scope is None:
            return _failure("HOST_SCOPE_REQUIRED")
        if self._scope.tenant_id != self._reader.selection()["catalogSnapshot"]["tenantId"]:
            return _failure("AUTHORIZATION_RESTRICTED")
        return None

    def _normalize(self, endpoint: str, resource_id: str, request: Mapping) -> dict | None:
        page_size = request.get("pageSize", 25)
        filters = request.get("filter", {})
        sort = request.get("sort", "id:asc")
        if not isinstance(page_size, int) or isinstance(page_size, bool) or not 1 <= page_size <= _MAX_PAGE_SIZE:
            return None
        if not isinstance(filters, Mapping) or filters:
            return None
        if sort != "id:asc" or not self._selection_matches(request.get("selection")):
            return None
        return {
            "endpoint": endpoint,
            "resourceId": resource_id,
            "selection": self._reader.selection(),
            "filter": (),
            "sort": sort,
            "pageSize": page_size,
            "scope": self._scope.authorization_context_ref,
        }

    def _selection_matches(self, supplied) -> bool:
        return isinstance(supplied, Mapping) and dict(supplied) == self._reader.selection()

    def _resume(self, cursor, normalized: dict) -> dict:
        if not isinstance(cursor, str) or not cursor:
            return _failure("INVALID_CURSOR")
        parsed = self._parse_token(cursor)
        if parsed is None:
            return _failure("CURSOR_SCOPE_MISMATCH")
        session_id, offset = parsed
        saved = self._sessions.get(session_id)
        if saved is None:
            if session_id in self._expired_sessions:
                return _failure("CURSOR_EXPIRED")
            return _failure("CURSOR_SCOPE_MISMATCH")
        if self._clock() > saved["expiresAt"]:
            return _failure("CURSOR_EXPIRED")
        if saved["binding"] != normalized:
            return _failure("CURSOR_SCOPE_MISMATCH")
        return self._page(saved["result"], normalized, offset, session_id)

    def _read(self, endpoint: str, resource_id: str) -> dict:
        if endpoint == "services":
            return self._reader.services()
        if endpoint == "service-changes":
            return self._reader.changes_for_service(resource_id)
        if endpoint == "analysis-entries":
            return self._reader.entries_for_analysis(resource_id)
        if endpoint == "change-builds":
            return self._reader.builds_for_change(resource_id)
        if endpoint == "build-analyses":
            return self._reader.analyses_for_build(resource_id)
        return self._reader.trace(resource_id)

    def _page(self, result: dict, binding: dict, offset: int, session_id: str | None = None) -> dict:
        result = deepcopy(result)
        items = result["items"]
        if result["status"]["state"] != "AVAILABLE":
            return {**result, "page": {"pageSize": binding["pageSize"], "truncated": False}, "provenance": {"origin": "local-history-http-boundary", "snapshots": result["selection"]}}
        page_size = binding["pageSize"]
        page_items = items[offset:offset + page_size]
        more = offset + page_size < len(items)
        page = {"pageSize": page_size, "truncated": more}
        response = {**result, "items": page_items, "page": page, "provenance": {"origin": "local-history-http-boundary", "snapshots": result["selection"]}}
        if more:
            if session_id is None:
                saved = {"binding": deepcopy(binding), "result": deepcopy(result), "expiresAt": self._clock() + self._ttl}
                retained_bytes = self._serialized_bytes(saved)
                if len(self._sessions) >= self._max_retained_cursors or self._retained_bytes + retained_bytes > self._max_retained_bytes:
                    return _failure("CURSOR_CAPACITY_EXCEEDED")
                session_id = secrets.token_urlsafe(18)
                self._sessions[session_id] = {**saved, "retainedBytes": retained_bytes}
                self._retained_bytes += retained_bytes
            response["page"] = {**page, "nextCursor": self._token(session_id, offset + page_size)}
            response["status"] = {"state": "TRUNCATED", "reasons": ["PAGE_LIMIT"]}
        return response

    def _token(self, session_id: str, offset: int) -> str:
        payload = f"{session_id}.{offset}".encode("ascii")
        signature = hmac.new(self._token_key, payload, hashlib.sha256).hexdigest()[:24]
        return f"{session_id}.{offset}.{signature}"

    def _parse_token(self, token: str) -> tuple[str, int] | None:
        if not 51 <= len(token) <= 70:
            return None
        parts = token.split(".")
        if len(parts) != 3:
            return None
        session_id, offset, signature = parts
        if not _CURSOR_SESSION_ID.fullmatch(session_id) or not _CURSOR_OFFSET.fullmatch(offset) or not _CURSOR_TAG.fullmatch(signature):
            return None
        expected = self._token(session_id, int(offset)).rsplit(".", 1)[1]
        if not hmac.compare_digest(signature, expected):
            return None
        return session_id, int(offset)

    @staticmethod
    def _serialized_bytes(value: dict) -> int:
        return len(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8"))

    def _purge_expired(self) -> None:
        now = self._clock()
        for session_id, saved in tuple(self._sessions.items()):
            if now > saved["expiresAt"]:
                self._retained_bytes -= saved["retainedBytes"]
                del self._sessions[session_id]
                self._expired_sessions[session_id] = None
        while len(self._expired_sessions) > self._max_retained_cursors:
            self._expired_sessions.popitem(last=False)
