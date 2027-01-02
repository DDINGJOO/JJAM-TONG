"""Tenant-pinned permissions for the local HTTPS service viewer."""
from functools import partial
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
from threading import Lock

from jjamtong.platform.evidence.contracts import identifier
from .evidence_inputs import _no_duplicates
from .runtime import MAX_CONFIG_BYTES

_SOURCE = {"summary", "comparison", "endpoints", "methods", "classes", "applications", "method", "graph"}
_TRACE = {"runtime_trace", "federated_runtime_trace", "federated_graph", "federated_method"}
_RUNTIME = _TRACE | {"runtime", "runtime_context", "trace_integrity"}


class ServiceAccess:
    """Select a bound read operation from the authenticated account, never the URL."""

    def __init__(self, workspace, path, federation=None):
        tenants = {identifier(item["tenant"]) for item in workspace.bindings.values()}
        if len(tenants) != 1:
            raise ValueError("All runtime bindings must belong to the access tenant")
        self.tenant = tenants.pop()
        if federation is not None and federation.tenant != self.tenant:
            raise ValueError("Federation tenant mismatch")
        self.workspace, self.federation = workspace, federation
        self.path = Path(path).absolute()
        self.members = ({item["id"] for item in federation.members} | set(federation.expected)) if federation else set()
        self._scope_key = secrets.token_bytes(32)
        self._scope_lock = Lock()
        self._observed_scopes = {}
        self._read_users()

    def _read_users(self):
        # Check the opened file so an atomic replacement cannot mix its metadata
        # with the bytes of a different policy.
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Expected a regular service access file")
            payload = stream.read(MAX_CONFIG_BYTES + 1)
        if len(payload) > MAX_CONFIG_BYTES:
            raise ValueError("Service access configuration exceeds budget")
        data = json.loads(payload, object_pairs_hook=_no_duplicates)
        if (not isinstance(data, dict) or set(data) != {"schema", "tenant", "users"}
                or data["schema"] != "jjamtong.service-access.v1" or not isinstance(data["users"], dict)):
            raise ValueError("Invalid service access configuration")
        if data["tenant"] != self.tenant:
            raise ValueError("Service access tenant mismatch")
        users = {}
        for user, grants in data["users"].items():
            if (not re.fullmatch(r"[a-z][a-z0-9._-]{0,63}", user)
                    or not isinstance(grants, dict) or set(grants) != {"runtime", "evidenceInputs", "peers"}
                    or type(grants["runtime"]) is not bool or type(grants["evidenceInputs"]) is not bool
                    or not isinstance(grants["peers"], list)
                    or not all(isinstance(peer, str) and peer in self.members for peer in grants["peers"])
                    or len(set(grants["peers"])) != len(grants["peers"])
                    or (not grants["runtime"] and (grants["peers"] or grants["evidenceInputs"]))):
                raise ValueError("Invalid service access grants")
            users[user] = (grants["runtime"], grants["evidenceInputs"], frozenset(grants["peers"]))
        return users

    def query_for(self, username, operation):
        return self.authorize(username, operation)[3]

    def _read_scope(self, username):
        try:
            grants = self._read_users().get(username)
        except (OSError, ValueError, RecursionError):
            return "unconfirmed", None
        if grants is None:
            return "denied", None
        runtime, inputs, peers = grants
        token = hmac.digest(self._scope_key, json.dumps([username, sorted(peers)]).encode(), "sha256").hex()
        return f"{int(runtime)}.{int(inputs)}.{token}", grants

    def authorize(self, username, operation):
        """Return the scope, its per-user revision, and the bound read grant and query."""
        # Serialize the read and its revision so concurrent requests cannot
        # label an older observation as newer. Hold no lock during the query.
        with self._scope_lock:
            scope, grants = self._read_scope(username)
            previous_scope, revision = self._observed_scopes.get(username, (None, 0))
            if previous_scope != scope:
                revision += 1
                self._observed_scopes[username] = (scope, revision)
        if grants is None:
            return scope, revision, None, None
        runtime, inputs, peers = grants
        if operation in _SOURCE or (inputs and operation == "evidence_inputs"):
            return scope, revision, True, getattr(self.workspace, operation)
        if runtime and operation in _RUNTIME:
            if self.federation and operation in _TRACE:
                return scope, revision, peers, partial(getattr(self.federation, operation), readable_peers=peers)
            return scope, revision, True, getattr(self.workspace, operation)
        # Collection status covers all modules, not a user's peer subset.
        return scope, revision, None, None
