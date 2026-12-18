"""Fail-closed local joins between collected source snapshots and trace evidence."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.tools.method_evidence.evidence import IDENTIFIER, build_identity, validate_index
from jjamtong.tools.module_sources import legacy_source_roots, module_digest, project_frame, records

MAX_CONFIG_BYTES = 1024 * 1024
MAX_JSON_BYTES = 10 * 1024 * 1024
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
MAX_SOURCE_FILES = 20_000
MAX_SOURCE_BYTES = 128 * 1024 * 1024
MAX_SOURCE_FILE_BYTES = 10 * 1024 * 1024


class SourceRuntimeWorkspace:
    """A read-only SourceWorkspace facade with optional exact runtime bindings."""
    def __init__(self, source_workspace, config=None, store=None):
        self._initialize(source_workspace, self._load_config(config), store)

    @classmethod
    def from_bytes(cls, source_workspace, config_payload_or_none, store=None):
        """Initialize runtime bindings from captured configuration bytes only.

        This does not capture runtime artifacts: their existing verification remains
        path-based and is performed only when a runtime query is requested.
        A subclass with extra state must call `_initialize(source_workspace,
        bindings, store)` and initialize that state explicitly.
        """
        workspace = cls.__new__(cls)
        workspace._initialize(source_workspace, cls._load_config_bytes(config_payload_or_none), store)
        return workspace

    def _initialize(self, source_workspace, bindings, store):
        self.source_workspace, self.store, self.bindings = source_workspace, store, bindings

    def __getattr__(self, name):
        return getattr(self.source_workspace, name)

    @staticmethod
    def _regular(path, limit):
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
            raise ValueError("Runtime input unavailable or exceeds budget")
        return path

    @classmethod
    def _read(cls, path, limit):
        with cls._regular(path, limit).open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Runtime input exceeds budget")
        return data

    @staticmethod
    def _canonical_repository(value):
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError("Invalid repository identity")
        return value.rstrip("/").removesuffix(".git")

    @classmethod
    def _load_config(cls, config):
        if config is None:
            return {}
        try:
            return cls._load_config_bytes(cls._read(config, MAX_CONFIG_BYTES))
        except (OSError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("Invalid runtime binding configuration") from error

    @classmethod
    def _load_config_bytes(cls, payload):
        if payload is None:
            return {}
        try:
            if type(payload) is not bytes or len(payload) > MAX_CONFIG_BYTES:
                raise ValueError("Runtime configuration exceeds budget")
            raw = json.loads(payload)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("Invalid runtime binding configuration") from error
        if not isinstance(raw, dict) or raw.get("schema") != "jjamtong.service-runtime-binding.v1" or not isinstance(raw.get("bindings"), list):
            raise ValueError("Unsupported runtime binding configuration")
        required = {"version", "sourceRoot", "repository", "revision", "module", "index", "manifest", "artifact", "tenant", "sourceId", "ref"}
        result = {}
        for item in raw["bindings"]:
            if not isinstance(item, dict) or set(item) not in (required, required | {"sourceRoots"}) or item.get("version") not in ("current", "baseline") or item["version"] in result:
                raise ValueError("Invalid runtime binding")
            if not isinstance(item["ref"], dict) or set(item["ref"]) != {"runId", "indexSha256"}:
                raise ValueError("Invalid runtime binding reference")
            if any(not isinstance(item[key], str) or not item[key] for key in required - {"ref"}):
                raise ValueError("Invalid runtime binding field")
            if not all(IDENTIFIER.fullmatch(item[key]) for key in ("module", "tenant", "sourceId")):
                raise ValueError("Invalid runtime binding identifier")
            if not isinstance(item["ref"]["runId"], str) or not IDENTIFIER.fullmatch(item["ref"]["runId"]):
                raise ValueError("Invalid runtime binding run ID")
            if not isinstance(item["ref"]["indexSha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["ref"]["indexSha256"]):
                raise ValueError("Invalid runtime binding index digest")
            cls._canonical_repository(item["repository"])
            if "sourceRoots" in item:
                roots = item["sourceRoots"]
                if (not isinstance(roots, list) or not roots or len(set(roots)) != len(roots) or any(
                        not isinstance(value, str) or not value or value != value.strip() or "\\" in value
                        or PurePosixPath(value).is_absolute()
                        or any(part in ("", ".", "..") for part in PurePosixPath(value).parts)
                        for value in roots)):
                    raise ValueError("Invalid runtime binding source roots")
            result[item["version"]] = item
        return result

    @staticmethod
    def _safe_project(root):
        root = Path(root)
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Runtime project root unavailable")
        return root

    @classmethod
    def _project_frame(cls, root, source_roots=None):
        root = cls._safe_project(root)
        roots = legacy_source_roots(root) if source_roots is None else source_roots
        return project_frame(root, roots), []

    @classmethod
    def _module_sources(cls, root, module, source_roots=None):
        root = cls._safe_project(root)
        roots = [f"{module}/src/main/java"] if source_roots is None else source_roots
        return module_digest(root, roots), {item["path"]: item["sha256"] for item in records(root, roots)}

    @classmethod
    def _snapshot_layout(cls, snapshot, module, binding_roots):
        layout = snapshot.data.get("provenance", {}).get("sourceLayout")
        if layout is None:
            return binding_roots
        if not isinstance(layout, dict) or layout.get("schema") != "jjamtong.source-layout.v1" or set(layout) != {"schema", "modules"} or not isinstance(layout["modules"], list):
            raise ValueError("Invalid snapshot source layout")
        if (not layout["modules"] or any(not isinstance(item, dict) or set(item) != {"id", "sourceRoots"}
                                          or not isinstance(item.get("id"), str) or not IDENTIFIER.fullmatch(item["id"])
                                          or not isinstance(item.get("sourceRoots"), list)
                                          for item in layout["modules"])
                or len({item["id"] for item in layout["modules"]}) != len(layout["modules"])):
            raise ValueError("Invalid snapshot source layout")
        entries = [item for item in layout["modules"] if item["id"] == module]
        if len(entries) != 1 or not isinstance(entries[0]["sourceRoots"], list):
            raise ValueError("Snapshot module source layout mismatch")
        roots = entries[0]["sourceRoots"]
        if binding_roots is not None and roots != binding_roots:
            raise ValueError("Runtime source roots mismatch")
        return roots

    @staticmethod
    def _git(root, *args):
        try:
            return subprocess.run(("git", "-C", str(root), *args), capture_output=True, text=True, timeout=3, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def _verify(self, version):
        binding = self.bindings.get(version)
        snapshot = self.source_workspace.current if version == "current" else self.source_workspace.baseline
        if not binding or not snapshot:
            return None, ["RUNTIME_BINDING_NOT_CONFIGURED"]
        try:
            root = self._safe_project(binding["sourceRoot"])
            manifest_bytes, index_bytes, artifact_bytes = (self._read(binding[key], MAX_ARTIFACT_BYTES if key == "artifact" else MAX_JSON_BYTES) for key in ("manifest", "index", "artifact"))
            manifest, index = json.loads(manifest_bytes), validate_index(json.loads(index_bytes))
            identity, manifest_identity = build_identity(index["buildIdentity"]), build_identity(manifest)
            ref = SnapshotRef(binding["tenant"], binding["ref"]["runId"], binding["ref"]["indexSha256"])
            service, provenance = snapshot.data.get("service", {}), snapshot.data.get("provenance", {})
            roots = self._snapshot_layout(snapshot, binding["module"], binding.get("sourceRoots"))
            layout = provenance.get("sourceLayout")
            frame_roots = ([source_root for entry in layout["modules"] for source_root in entry["sourceRoots"]]
                           if layout is not None else None)
            snapshot_frame, _ = self._project_frame(root, frame_roots)
            module_digest, source_files = self._module_sources(root, binding["module"], roots)
            expected = {entry["path"]: entry["sha256"] for entry in manifest.get("sourceFiles", [])}
            remote = self._git(root, "config", "--get", "remote.origin.url")
            if (index.get("analysisRunId") != ref.run_id or index.get("indexSha256") != ref.index_sha256 or identity != manifest_identity
                    or identity["module"] != binding["module"] or identity["revision"] != binding["revision"]
                    or self._canonical_repository(identity["repository"]) != self._canonical_repository(binding["repository"])
                    or manifest.get("sourceState") != "clean" or not expected or expected != source_files
                    or (binding.get("sourceRoots") is not None and manifest.get("sourceRoots") != roots)
                    or index["input"].get("sourceTreeSha256") != module_digest or index["input"].get("artifactSha256") != identity["artifactSha256"]
                    or hashlib.sha256(artifact_bytes).hexdigest() != identity["artifactSha256"]
                    or snapshot.identity().get("sourceSha256") != snapshot_frame or snapshot.identity().get("revision") != binding["revision"]
                    or service.get("dirty") is not False or self._git(root, "rev-parse", "HEAD") != binding["revision"]
                    or self._git(root, "status", "--porcelain", "--untracked-files=all")
                    or self._canonical_repository(remote) != self._canonical_repository(binding["repository"])
                    or provenance.get("repositoryFingerprintSha256") != hashlib.sha256(remote.encode()).hexdigest()):
                raise ValueError("Runtime identity mismatch")
            second_frame, _ = self._project_frame(root, frame_roots)
            if (snapshot_frame != second_frame or manifest_bytes != self._read(binding["manifest"], MAX_JSON_BYTES)
                    or index_bytes != self._read(binding["index"], MAX_JSON_BYTES) or artifact_bytes != self._read(binding["artifact"], MAX_ARTIFACT_BYTES)):
                raise ValueError("Runtime inputs changed during verification")
            return {"binding": binding, "index": index, "ref": ref, "identity": identity}, []
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
            return None, ["RUNTIME_BINDING_MISMATCH"]

    def runtime_context(self, params):
        self.source_workspace._params(params, ())
        items = []
        for version in ("current", "baseline"):
            verified, reasons = self._verify(version)
            item = {"snapshotVersion": version, "availability": "LINKED" if verified else ("NOT_CONFIGURED" if not self.bindings.get(version) else "MISMATCH"), "reasons": reasons}
            if verified:
                item.update({"buildIdentity": verified["identity"], "ref": {"runId": verified["ref"].run_id, "indexSha256": verified["ref"].index_sha256}})
            items.append(item)
        return {"bindings": items}

    def _selection(self, params):
        self.source_workspace._params(params, ("endpoint_id", "method_id", "limit", "offset", "version", "match"))
        endpoint, method_id = params.get("endpoint_id"), params.get("method_id")
        match = params.get("match", "handler")
        if match not in ("handler", "route") or (match == "route" and not endpoint):
            raise ValueError("Route matching requires an endpoint")
        if bool(endpoint) == bool(method_id):
            raise ValueError("Choose exactly one endpoint or method")
        snapshot = self.source_workspace._snapshot(params, ("endpoint_id", "method_id", "limit", "offset", "match"))
        if endpoint:
            route = next((item for item in snapshot.routes if item["id"] == endpoint), None)
            if not route:
                raise KeyError(endpoint)
            method = snapshot.index.get(route.get("handlerId"))
            selection = {"endpointId": endpoint, "methodId": route.get("handlerId")}
            if match == "route":
                selection.update(httpMethod=route["httpMethod"], httpRoute=route["path"])
            return snapshot, method, selection, "HTTP_ROUTE_OBSERVED" if match == "route" else "HANDLER_EXECUTION_CANDIDATE", None if method else "ENDPOINT_HANDLER_UNRESOLVED"
        if method_id not in snapshot.index:
            raise KeyError(method_id)
        return snapshot, snapshot.index[method_id], {"methodId": method_id}, "METHOD_EXECUTION_CANDIDATE", None

    @staticmethod
    def _symbols(index, method, module):
        if method.get("module") != module or not all(isinstance(method.get(key), str) and method[key] for key in ("className", "name")):
            return []
        return [item for item in index["methods"] if item["module"] == module and item["class"] == method["className"] and item["name"] == method["name"]]

    def _runtime(self, params):
        snapshot, method, selection, basis, unresolved = self._selection(params)
        limit = self.source_workspace._number(params, "limit", 50, 1, 100)
        offset = self.source_workspace._number(params, "offset", 0, 0, 10000)
        verified, reasons = self._verify(snapshot.version)
        result = {"availability": "LINKED" if verified else ("NOT_CONFIGURED" if not self.bindings.get(snapshot.version) else "MISMATCH"), "snapshotVersion": snapshot.version, "snapshotIdentity": snapshot.identity(), "selection": selection, "basis": basis, "traces": [], "hasMore": False, "offset": offset, "limit": limit, "reasons": reasons, "limitations": ["A handler is an execution candidate, not direct HTTP-route observation.", "OTLP namespace/function lacks a JVM descriptor; overloads are not selected automatically."]}
        if unresolved:
            result.update(availability="UNRESOLVED", reasons=[unresolved]); return result, None
        if not verified:
            return result, None
        symbols = self._symbols(verified["index"], method, verified["binding"]["module"])
        result.update({"buildIdentity": verified["identity"], "ref": {"runId": verified["ref"].run_id, "indexSha256": verified["ref"].index_sha256}})
        if basis == "HTTP_ROUTE_OBSERVED":
            if method.get("module") != verified["binding"]["module"]:
                result.update(availability="UNRESOLVED", reasons=["SOURCE_METHOD_NOT_IN_EXACT_INDEX"])
                return result, None
            result["limitations"] = ["SERVER method and route template are observed; the source route-to-handler mapping is static.", "Missing spans do not prove non-execution; overload descriptors are not collected."]
            return result, (verified, None)
        if not symbols:
            result.update(availability="UNRESOLVED", reasons=["SOURCE_METHOD_NOT_IN_EXACT_INDEX"]); return result, None
        if len(symbols) != 1:
            result.update(availability="UNRESOLVED", reasons=["OVERLOAD_AMBIGUITY"], candidates=symbols); return result, None
        result["symbolSelection"] = symbols[0]
        return result, (verified, symbols[0])

    def runtime(self, params):
        result, target = self._runtime(params)
        if not target:
            return result
        limit, offset = self.source_workspace._number(params, "limit", 50, 1, 100), self.source_workspace._number(params, "offset", 0, 0, 10000)
        verified, symbol = target
        if self.store is None:
            raise ValueError("Runtime trace store is not configured")
        if result["basis"] == "HTTP_ROUTE_OBSERVED":
            selection = result["selection"]
            listed = self.store.query_traces_for_route(verified["binding"]["tenant"], verified["binding"]["sourceId"], verified["ref"], selection["httpMethod"], selection["httpRoute"], limit, offset)
        else:
            listed = self.store.query_traces_for_symbol(verified["binding"]["tenant"], verified["binding"]["sourceId"], verified["ref"], symbol, limit, offset)
        result.update({key: value for key, value in listed.items() if key != "selection"})
        return result

    def runtime_trace_bounded(self, params, max_spans=100):
        """Resolve a selected origin trace, with an optional store-side span cap.

        The selection and exact runtime binding checks intentionally precede the
        bounded detail read.  Federation uses this internal seam; public v1
        callers continue through :meth:`runtime_trace` unchanged.
        """
        self.source_workspace._params(params, ("endpoint_id", "method_id", "trace_id", "version", "match"))
        trace_id = params.get("trace_id")
        if not trace_id:
            raise ValueError("trace_id required")
        result, target = self._runtime({key: value for key, value in params.items() if key != "trace_id"})
        if not target:
            return result
        verified, symbol = target
        # This scope comes from the binding that was just verified, never from
        # trace-store payload data.  Federation uses it for exact origin joins.
        result["runtimeScope"] = {"tenant": verified["binding"]["tenant"],
                                  "sourceId": verified["binding"]["sourceId"]}
        if self.store is None:
            raise ValueError("Runtime trace store is not configured")
        if result["basis"] == "HTTP_ROUTE_OBSERVED":
            selection = result["selection"]
            matches = self.store.trace_matches_route(verified["binding"]["tenant"], verified["binding"]["sourceId"], verified["ref"], selection["httpMethod"], selection["httpRoute"], trace_id)
        else:
            matches = self.store.trace_matches_symbol(verified["binding"]["tenant"], verified["binding"]["sourceId"], verified["ref"], symbol, trace_id)
        if not matches:
            result.update(availability="UNRESOLVED", reasons=["TRACE_NOT_OBSERVED_FOR_SELECTION"]); return result
        trace_args = (verified["binding"]["tenant"], verified["binding"]["sourceId"], verified["ref"], trace_id)
        result["trace"] = (self.store.query_trace(*trace_args, max_spans=max_spans) if max_spans is not None
                           else self.store.query_trace(*trace_args))
        result["source"] = result["trace"].get("source", {"sourceId": verified["binding"]["sourceId"]})
        return result

    def runtime_trace(self, params):
        # Preserve the legacy v1 unlimited detail query and result shape.
        result = self.runtime_trace_bounded(params, max_spans=None)
        result.pop("runtimeScope", None)
        return result
