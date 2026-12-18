"""Bounded, local-only joins over independently verified runtime snapshots."""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from jjamtong.platform.evidence.contracts import EvidenceTimeout
from .evidence_inputs import _no_duplicates
from .runtime import MAX_CONFIG_BYTES, SourceRuntimeWorkspace
from .workspace import SourceWorkspace

try:
    import psycopg
except ModuleNotFoundError:  # The base local runtime has no PostgreSQL-backed store.
    PEER_ACCESS_ERRORS = (PermissionError,)
    RECOVERABLE_PEER_STORE_ERRORS = (EvidenceTimeout,)
else:
    PEER_ACCESS_ERRORS = (PermissionError, psycopg.errors.InsufficientPrivilege,
                          psycopg.errors.InvalidAuthorizationSpecification)
    RECOVERABLE_PEER_STORE_ERRORS = (EvidenceTimeout, psycopg.errors.QueryCanceled,
                                     psycopg.OperationalError, psycopg.InterfaceError)

SCHEMA = "jjamtong.runtime-federation.v1"
MAX_MEMBERS, MAX_SPANS_PER_MEMBER, MAX_SPANS_TOTAL = 8, 100, 400


class FederationWorkspace:
    """Augment a live runtime result; request data never selects a member source."""

    def __init__(self, workspace, config, store=None):
        self.workspace = workspace
        self.store = store if store is not None else getattr(workspace, "store", None)
        raw = self._read_config(config)
        self.environment, self.members = raw["environment"], []
        seen_ids, seen_streams, tenant = set(), set(), None
        for item in raw["members"]:
            member_id, binding = item["id"], item["runtimeBinding"]
            if not isinstance(member_id, str) or not self._identifier(member_id):
                raise ValueError("Invalid federation member ID")
            if member_id in seen_ids or not isinstance(binding, dict) or "version" in binding:
                raise ValueError("Invalid federation member")
            v1 = {"schema": "jjamtong.service-runtime-binding.v1", "bindings": [{**binding, "version": "current"}]}
            binding = SourceRuntimeWorkspace._load_config_bytes(json.dumps(v1, separators=(",", ":")).encode())["current"]
            if tenant is None: tenant = binding["tenant"]
            elif tenant != binding["tenant"]: raise ValueError("Federation members must share a tenant")
            stream = (binding["tenant"], binding["sourceId"], binding["ref"]["runId"], binding["ref"]["indexSha256"])
            if stream in seen_streams: raise ValueError("Duplicate federation stream binding")
            source = SourceWorkspace.from_bytes(self._snapshot_bytes(item["sourceSnapshot"]))
            runtime = SourceRuntimeWorkspace.from_bytes(source, json.dumps(v1, separators=(",", ":")).encode(), self.store)
            self.members.append({"id": member_id, "workspace": runtime, "binding": binding})
            seen_ids.add(member_id); seen_streams.add(stream)
        self.tenant = tenant
        # Expected streams describe a bounded coverage check, never a new read grant.
        self.expected = self._expected(raw.get("expectedStreams", []))

    @classmethod
    def _expected(cls, items):
        if not isinstance(items, list) or len(items) > MAX_MEMBERS:
            raise ValueError("Invalid expected streams")
        expected = {}
        for item in items:
            if (not isinstance(item, dict) or set(item) != {"id", "sourceId", "runId", "indexSha256"}
                    or not all(cls._identifier(item[k]) for k in ("id", "sourceId", "runId"))
                    or not isinstance(item["indexSha256"], str)
                    or not re.fullmatch("[0-9a-f]{64}", item["indexSha256"]) or item["id"] in expected):
                raise ValueError("Invalid expected stream")
            expected[item["id"]] = (item["sourceId"], item["runId"], item["indexSha256"])
        return expected

    @staticmethod
    def _identifier(value):
        from jjamtong.tools.method_evidence.evidence import IDENTIFIER
        return isinstance(value, str) and bool(IDENTIFIER.fullmatch(value))

    @classmethod
    def _read_config(cls, config):
        try: raw = json.loads(SourceRuntimeWorkspace._read(config, MAX_CONFIG_BYTES), object_pairs_hook=_no_duplicates)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error: raise ValueError("Invalid federation configuration") from error
        if (not isinstance(raw, dict) or set(raw) - {"expectedStreams"} != {"schema", "environment", "members"} or raw.get("schema") != SCHEMA
                or not cls._identifier(raw.get("environment")) or not isinstance(raw.get("members"), list) or not 1 <= len(raw["members"]) <= MAX_MEMBERS):
            raise ValueError("Invalid federation configuration")
        if any(not isinstance(item, dict) or set(item) != {"id", "sourceSnapshot", "runtimeBinding"} for item in raw["members"]): raise ValueError("Invalid federation member")
        return raw

    @staticmethod
    def _snapshot_bytes(path):
        if not isinstance(path, str) or not path: raise ValueError("Invalid federation source snapshot")
        return SourceRuntimeWorkspace._read(Path(path), MAX_CONFIG_BYTES * 10)

    def __getattr__(self, name): return getattr(self.workspace, name)
    @staticmethod
    def _ref(verified): return {"runId": verified["ref"].run_id, "indexSha256": verified["ref"].index_sha256}
    @staticmethod
    def _safe_path(value): return isinstance(value, str) and value and "\\" not in value and not PurePosixPath(value).is_absolute() and all(part not in ("", ".", "..") for part in PurePosixPath(value).parts)

    @classmethod
    def _locator(cls, item, provenance):
        locator = {key: item[key] for key in ("className", "name", "module", "line", "signature") if key in item}
        locator["methodId"], locator["provenance"] = item["id"], provenance
        if cls._safe_path(item.get("path")):
            locator["path"] = item["path"]
        return locator

    @classmethod
    def _locator_evidence(cls, member, trace):
        """Map trace symbols conservatively; a name alone never selects an overload."""
        symbols = {(span.get("class"), span.get("method"), span.get("signature"))
                   for span in trace.get("spans", [])
                   if isinstance(span, dict) and isinstance(span.get("class"), str)
                   and isinstance(span.get("method"), str)
                   and ("signature" not in span or isinstance(span.get("signature"), str))}
        observed, unresolved = [], []
        for class_name, name, signature in sorted(symbols, key=lambda item: (item[0], item[1], item[2] or "")):
            matches = [item for item in member["workspace"].source_workspace.current.index.values()
                       if item.get("module") == member["binding"]["module"]
                       and item.get("className") == class_name and item.get("name") == name]
            if signature is not None:
                matches = [item for item in matches if item.get("signature") == signature]
                provenance = "TRACE_CLASS_METHOD_SIGNATURE"
            else:
                provenance = "TRACE_CLASS_METHOD_UNIQUE"
            candidates = [cls._locator(item, "STATIC_CANDIDATE") for item in sorted(matches, key=lambda item: item["id"])]
            if len(matches) == 1:
                observed.append(cls._locator(matches[0], provenance))
            elif len(matches) > 1:
                unresolved.append({"className": class_name, "name": name,
                                   "reason": "OVERLOAD_SIGNATURE_UNAVAILABLE",
                                   "provenance": "TRACE_CLASS_METHOD_NO_SIGNATURE",
                                   "candidateLocators": candidates})
        return observed, unresolved

    @classmethod
    def _locators(cls, member, trace):
        return cls._locator_evidence(member, trace)[0]

    @staticmethod
    def _same_origin(result, verified):
        if not verified or result.get("buildIdentity") != verified["identity"] or result.get("ref") != FederationWorkspace._ref(verified): return False
        scope, binding = result.get("runtimeScope"), verified["binding"]
        return (isinstance(scope, dict) and scope == {"tenant": binding["tenant"],
                                                       "sourceId": binding["sourceId"]})

    def _origin_member(self, result):
        matches = []
        for member in self.members:
            binding = member["binding"]
            if (result.get("runtimeScope") != {"tenant": binding["tenant"], "sourceId": binding["sourceId"]}
                    or result.get("ref") != binding["ref"]):
                continue
            verified, _ = member["workspace"]._verify("current")
            if self._same_origin(result, verified): matches.append((member, verified))
        return matches[0] if len(matches) == 1 else (None, None)

    def _member_trace(self, member, trace_id, max_spans):
        verified, reasons = member["workspace"]._verify("current"); base = {"id": member["id"], "reasons": list(reasons)}
        if not verified: return {**base, "status": "MISMATCH", "ref": member["binding"]["ref"]}
        if max_spans <= 0: return {**base, "status": "PARTIAL", "reasons": base["reasons"] + ["FEDERATION_SPAN_LIMIT"], "ref": self._ref(verified), "buildIdentity": verified["identity"]}
        try: trace = self.store.query_trace(verified["binding"]["tenant"], verified["binding"]["sourceId"], verified["ref"], trace_id, max_spans=max_spans)
        except RECOVERABLE_PEER_STORE_ERRORS:
            return {**base, "status": "UNAVAILABLE", "reasons": base["reasons"] + ["PEER_TRACE_UNAVAILABLE"], "ref": self._ref(verified), "buildIdentity": verified["identity"]}
        source_methods, unresolved_methods = self._locator_evidence(member, trace)
        return {**base, "status": trace.get("status", "PARTIAL"), "reasons": base["reasons"] + list(trace.get("reasons", [])), "ref": self._ref(verified), "buildIdentity": verified["identity"], "trace": trace, "sourceMethods": source_methods, "unresolvedSourceMethods": unresolved_methods}

    def _base_params(self, params, navigation=False):
        if not isinstance(params, dict): raise ValueError("Invalid query")
        extra = {"member_id", "target_member_id", "target_method_id"} if navigation else {"member_id"}
        allowed = {"endpoint_id", "method_id", "trace_id", "match", "version", "workspace_generation"} | extra
        if set(params) - allowed or not params.get("trace_id"): raise ValueError("Unsupported query field" if set(params) - allowed else "trace_id required")
        return {key: value for key, value in params.items() if key not in extra}

    def _live_origin(self, params):
        query = self._base_params(params)
        try:
            bounded_trace = self.workspace.runtime_trace_bounded
        except AttributeError:
            # Never replace a missing bounded capability with an unlimited read.
            return {"availability": "UNRESOLVED", "reasons": ["FEDERATION_BOUNDED_TRACE_UNAVAILABLE"]}, query
        if not callable(bounded_trace):
            return {"availability": "UNRESOLVED", "reasons": ["FEDERATION_BOUNDED_TRACE_UNAVAILABLE"]}, query
        # LiveSourceWorkspace dynamic methods accept only the params map;
        # the bounded method owns its federation-safe default cap.
        return bounded_trace(query), query

    @staticmethod
    def _relation_gaps(entries, trace_id):
        # Correlate only observed span IDs within this exact trace. A link to
        # another trace never acts as a parent or triggers another lookup.
        owners = {}
        for entry in entries:
            for span in entry.get("trace", {}).get("spans", []):
                if span.get("spanId"):
                    owners.setdefault(span["spanId"], set()).add(entry["id"])
        reasons = set()
        for entry in entries:
            trace = entry.get("trace", {})
            for parent in trace.get("observedParents", []):
                if len(owners.get(parent.get("parentSpanId"), ())) != 1:
                    reasons.add("PARENT_TARGET_UNKNOWN")
            for edge in trace.get("observedSpanLinks", []):
                link = edge["link"]
                if link.get("traceId") != trace_id or len(owners.get(link.get("spanId"), ())) != 1:
                    reasons.add("SPAN_LINK_TARGET_UNKNOWN")
        return reasons

    def federated_runtime_trace(self, params, *, readable_peers=None):
        origin, query = self._live_origin(params); result = dict(origin); member, verified = self._origin_member(origin)
        asserted = params.get("member_id")
        if asserted is not None and not isinstance(asserted, str): raise ValueError("Invalid federation member ID")
        if member is None or "trace" not in origin or (asserted is not None and asserted != member["id"]):
            result["federation"] = {"environment": self.environment, "status": "UNRESOLVED", "members": [], "reasons": ["FEDERATION_ORIGIN_NOT_EXACT_MEMBER"], "limits": {"members": MAX_MEMBERS, "spansPerMember": MAX_SPANS_PER_MEMBER, "spansTotal": MAX_SPANS_TOTAL}}
            return result
        trace = origin["trace"]
        source_methods, unresolved_methods = self._locator_evidence(member, trace)
        origin_entry = {"id": member["id"], "status": trace.get("status", "PARTIAL"), "reasons": list(trace.get("reasons", [])), "ref": self._ref(verified), "buildIdentity": verified["identity"], "trace": trace, "sourceMethods": source_methods, "unresolvedSourceMethods": unresolved_methods}
        entries, remaining = [], MAX_SPANS_TOTAL - MAX_SPANS_PER_MEMBER
        reasons = set()
        registered = {}
        for candidate in self.members:
            key = candidate["id"]
            if candidate is not member and readable_peers is not None and key not in readable_peers:
                reasons.add("PEER_ACCESS_DENIED")
                continue
            binding = candidate["binding"]
            registered[key] = (binding["sourceId"], binding["ref"]["runId"], binding["ref"]["indexSha256"])
            if candidate is member:
                entries.append(origin_entry)
                continue
            if key in self.expected and self.expected[key] != registered[key]:
                # A registered alternative cannot stand in for a pinned build.
                continue
            try:
                entry = self._member_trace(candidate, query["trace_id"], min(MAX_SPANS_PER_MEMBER, remaining))
            except PEER_ACCESS_ERRORS:
                reasons.add("PEER_ACCESS_DENIED")
                continue
            remaining -= len(entry.get("trace", {}).get("spans", []))
            entries.append(entry)
        for key, stream in self.expected.items():
            if key != member["id"] and readable_peers is not None and key not in readable_peers:
                reasons.add("PEER_ACCESS_DENIED")
            elif key not in registered:
                reasons.add("SERVICE_NOT_REGISTERED")
            elif registered[key] != stream:
                reasons.add("BUILD_NOT_REGISTERED")
        reasons.update(self._relation_gaps(entries, query["trace_id"]))
        observed = not reasons and all(item["status"] == "OBSERVED" for item in entries)
        result["federation"] = {
            "environment": self.environment, "status": "OBSERVED" if observed else "PARTIAL",
            "outsideRegistry": "UNKNOWN", "reasons": sorted(reasons), "members": entries,
            "observedParents": [{"memberId": item["id"], "observedParents": item["trace"].get("observedParents", [])}
                                for item in entries if "trace" in item],
            "observedSpanLinks": [{"memberId": item["id"], "observedSpanLinks": item["trace"].get("observedSpanLinks", [])}
                                  for item in entries if "trace" in item],
            "limits": {"members": MAX_MEMBERS, "spansPerMember": MAX_SPANS_PER_MEMBER, "spansTotal": MAX_SPANS_TOTAL}}
        return result

    runtime_trace = federated_runtime_trace

    def _target(self, params, readable_peers):
        self._base_params(params, True)
        origin_params = {key: value for key, value in params.items() if key not in {"target_member_id", "target_method_id"}}
        result = self.federated_runtime_trace(origin_params, readable_peers=readable_peers); member_id, method_id = params.get("target_member_id"), params.get("target_method_id")
        if not isinstance(member_id, str) or not isinstance(method_id, str): raise ValueError("target_member_id and target_method_id required")
        member = next((item for item in self.members if item["id"] == member_id), None)
        entry = next((item for item in result["federation"]["members"] if item["id"] == member_id), None)
        return (member, result) if entry and method_id in {item["methodId"] for item in entry.get("sourceMethods", [])} else (None, result)

    def federated_method(self, params, *, readable_peers=None):
        member, result = self._target(params, readable_peers)
        if member is None: return {**result, "availability": "UNRESOLVED", "reasons": ["FEDERATION_TARGET_NOT_OBSERVED"]}
        return {"federation": result["federation"], "originTrace": result["trace"], "targetIdentity": member["workspace"].source_workspace.current.identity(), "method": member["workspace"].source_workspace.method({"id": params["target_method_id"], "version": "current"})}

    def federated_graph(self, params, *, readable_peers=None):
        member, result = self._target(params, readable_peers)
        if member is None: return {**result, "availability": "UNRESOLVED", "reasons": ["FEDERATION_TARGET_NOT_OBSERVED"]}
        graph = member["workspace"].source_workspace.graph({"method_id": params["target_method_id"], "version": "current"})
        graph["executionCoverage"] = "STATIC_CANDIDATES_ONLY"
        return {"federation": result["federation"], "originTrace": result["trace"], "targetIdentity": member["workspace"].source_workspace.current.identity(), "graph": graph}
