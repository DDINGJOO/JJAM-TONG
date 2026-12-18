"""Fixed, tenant-pinned permissions for the local HTTPS service viewer."""
from functools import partial
import json
import re

from jjamtong.platform.evidence.contracts import identifier
from .evidence_inputs import _no_duplicates
from .runtime import MAX_CONFIG_BYTES, SourceRuntimeWorkspace

_SOURCE = {"summary", "comparison", "endpoints", "methods", "classes", "applications", "method", "graph"}
_TRACE = {"runtime_trace", "federated_runtime_trace", "federated_graph", "federated_method"}
_RUNTIME = _TRACE | {"runtime", "runtime_context", "trace_integrity"}


class ServiceAccess:
    """Select a bound read operation from the authenticated account, never the URL."""

    def __init__(self, workspace, path, federation=None):
        data = json.loads(SourceRuntimeWorkspace._read(path, MAX_CONFIG_BYTES), object_pairs_hook=_no_duplicates)
        if (not isinstance(data, dict) or set(data) != {"schema", "tenant", "users"}
                or data["schema"] != "jjamtong.service-access.v1" or not isinstance(data["users"], dict)):
            raise ValueError("Invalid service access configuration")
        self.tenant = identifier(data["tenant"])
        if {item["tenant"] for item in workspace.bindings.values()} != {self.tenant}:
            raise ValueError("All runtime bindings must belong to the access tenant")
        if federation is not None and federation.tenant != self.tenant:
            raise ValueError("Federation tenant mismatch")
        members = ({item["id"] for item in federation.members} | set(federation.expected)) if federation else set()
        self.workspace, self.federation, self.users = workspace, federation, {}
        for user, grants in data["users"].items():
            if (not re.fullmatch(r"[a-z][a-z0-9._-]{0,63}", user)
                    or not isinstance(grants, dict) or set(grants) != {"runtime", "evidenceInputs", "peers"}
                    or type(grants["runtime"]) is not bool or type(grants["evidenceInputs"]) is not bool
                    or not isinstance(grants["peers"], list)
                    or not all(isinstance(peer, str) and peer in members for peer in grants["peers"])
                    or len(set(grants["peers"])) != len(grants["peers"])
                    or (not grants["runtime"] and (grants["peers"] or grants["evidenceInputs"]))):
                raise ValueError("Invalid service access grants")
            self.users[user] = (grants["runtime"], grants["evidenceInputs"], frozenset(grants["peers"]))

    def query_for(self, username, operation):
        if username not in self.users:
            return None
        runtime, inputs, peers = self.users[username]
        if operation in _SOURCE or (inputs and operation == "evidence_inputs"):
            return getattr(self.workspace, operation)
        if runtime and operation in _RUNTIME:
            if self.federation and operation in _TRACE:
                return partial(getattr(self.federation, operation), readable_peers=peers)
            return getattr(self.workspace, operation)
        # Collection status covers all modules, not a user's peer subset.
        return None
