"""Atomically select immutable local analysis generations; never run target code."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import threading

from jjamtong.platform.evidence.contracts import VersionMismatch
from .evidence_inputs import (EvidenceInputsWorkspace, MAX_CAPTURED_INPUTS,
                              MAX_CAPTURED_INPUT_BYTES, MAX_INPUT_BYTES as MAX_EVIDENCE_BYTES,
                              _json_bytes, _json_depth)
from .runtime import SourceRuntimeWorkspace, MAX_CONFIG_BYTES
from .workspace import SourceWorkspace

MAX_POINTER_BYTES = 64 * 1024
MAX_INPUT_BYTES = 64 * 1024 * 1024
SCHEMA = "jjamtong.service-workspace.v1"
SCHEMA_V2 = "jjamtong.service-workspace.v2"
METHODS = frozenset(("comparison", "endpoints", "classes", "methods", "applications", "method", "graph",
                     "runtime", "runtime_trace", "runtime_trace_bounded", "runtime_context", "evidence_inputs"))


def _read(path, limit):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Workspace input must be a regular file")
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise ValueError("Workspace input exceeds byte budget")
    return value


def _entry(base, entry):
    if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
        raise ValueError("Invalid workspace input")
    name, digest = entry["path"], entry["sha256"]
    if not isinstance(name, str) or not name or Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("Workspace path must be relative and contained")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid workspace digest")
    path = base / name
    part = path
    while part != base:
        if part.is_symlink():
            raise ValueError("Workspace symlinks are not supported")
        part = part.parent
    if base.is_symlink():
        raise ValueError("Workspace symlinks are not supported")
    if not path.resolve().is_relative_to(base.resolve()):
        raise ValueError("Workspace input escaped publication directory")
    if hashlib.sha256(_read(path, MAX_INPUT_BYTES)).hexdigest() != digest:
        raise ValueError("Workspace input digest differs")
    return path


def _json(raw):
    """Strict, depth-bounded JSON for the captured v2 publication boundary."""
    value = _json_bytes(raw)
    _json_depth(value)
    return value


def _name(value):
    if (not isinstance(value, str) or not value or value != value.strip() or "\\" in value
            or "\x00" in value
            or PurePosixPath(value).is_absolute()
            or any(part in ("", ".", "..") for part in value.split("/"))
            or PurePosixPath(value).as_posix() != value):
        raise ValueError("Workspace path must be canonical relative POSIX")
    return value


def _entry_shape(entry):
    if (not isinstance(entry, dict) or set(entry) != {"path", "sha256"}
            or not isinstance(entry["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
        raise ValueError("Invalid workspace input")
    return _name(entry["path"])


class _Capture:
    """One bounded byte/hash snapshot for each unique publication path."""
    def __init__(self, base, *, read_file=None):
        self.base = base
        self.values = {}
        self.read_file = read_file
        if read_file is not None:
            return  # The caller supplies a reader confined to its open publication directory.
        # These OS-owned macOS compatibility aliases are also accepted by the
        # legacy input loader. Custom links, including publication parents, fail.
        for part in (base, *base.parents):
            if part.is_symlink() and part not in {Path("/tmp"), Path("/var")}:
                raise ValueError("Workspace symlinks are not supported")

    def read(self, name, limit):
        name = _name(name)
        reader = self.read_file
        path = self._input_path(name) if reader is None else None
        if name not in self.values:
            raw = _read(path, limit) if reader is None else reader(name, limit)
            self.values[name] = (raw, hashlib.sha256(raw).hexdigest())
        raw, digest = self.values[name]
        if len(raw) > limit:
            raise ValueError("Workspace input exceeds byte budget")
        return raw, digest

    def _input_path(self, name):
        path = self.base / name
        if path.is_symlink():
            raise ValueError("Workspace symlinks are not supported")
        part = path.parent
        while part != self.base:
            if part.is_symlink():
                raise ValueError("Workspace symlinks are not supported")
            part = part.parent
        if not path.resolve().is_relative_to(self.base.resolve()):
            raise ValueError("Workspace input escaped publication directory")
        return path

    def entry(self, path, limit):
        if path is None:
            return None
        try:
            name = Path(path).absolute().relative_to(self.base).as_posix()
        except ValueError as error:
            raise ValueError("Workspace inputs must share publication directory") from error
        return {"path": name, "sha256": self.read(name, limit)[1]}

    def verify(self, entry, limit):
        name = _entry_shape(entry)
        raw, digest = self.read(name, limit)
        if digest != entry["sha256"]:
            raise ValueError("Workspace input digest differs")
        return raw


def _pointer_value(raw):
    value = _json(raw)
    schema = value.get("schema") if isinstance(value, dict) else None
    expected = {"schema", "generation", "current", "baseline", "runtime"}
    if schema == SCHEMA_V2:
        expected.add("evidenceInputs")
    if (not isinstance(value, dict) or set(value) != expected or schema not in (SCHEMA, SCHEMA_V2)
            or not isinstance(value.get("generation"), str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value["generation"])):
        raise ValueError("Invalid workspace pointer")
    return value


def _v2_workspace(base, value, store=None, capture=None):
    capture = capture if capture is not None else _Capture(base)
    # Validate every declaration before opening candidate input files.
    for key in ("current", "baseline", "runtime"):
        if key == "current" or value[key] is not None:
            _entry_shape(value[key])
    evidence = value["evidenceInputs"]
    dependencies = {}
    if evidence is not None:
        if (not isinstance(evidence, dict) or set(evidence) != {"config", "dependencies"}
                or not isinstance(evidence["dependencies"], list)
                or len(evidence["dependencies"]) > MAX_CAPTURED_INPUTS):
            raise ValueError("Invalid workspace evidence inputs")
        _entry_shape(evidence["config"])
        for entry in evidence["dependencies"]:
            name = _entry_shape(entry)
            if name in dependencies:
                raise ValueError("Duplicate workspace dependency")
            dependencies[name] = entry
    current = capture.verify(value["current"], MAX_INPUT_BYTES)
    baseline = capture.verify(value["baseline"], MAX_INPUT_BYTES) if value["baseline"] is not None else None
    runtime = capture.verify(value["runtime"], MAX_CONFIG_BYTES) if value["runtime"] is not None else None
    for raw in (current, baseline, runtime):
        if raw is not None:
            _json(raw)
    config, inputs = None, None
    if evidence is not None:
        config = capture.verify(evidence["config"], MAX_CONFIG_BYTES)
        names = EvidenceInputsWorkspace.evidence_input_paths(config)
        parent = PurePosixPath(evidence["config"]["path"]).parent
        paths = {name: (parent / name).as_posix() for name in names}
        if set(paths.values()) != set(dependencies):
            raise ValueError("Workspace dependencies differ from configured inputs")
        inputs = {name: capture.verify(dependencies[path], MAX_EVIDENCE_BYTES) for name, path in paths.items()}
        if sum(len(raw) for raw in inputs.values()) > MAX_CAPTURED_INPUT_BYTES:
            raise ValueError("Workspace evidence exceeds aggregate byte budget")
    source = SourceWorkspace.from_bytes(current, baseline)
    return EvidenceInputsWorkspace.from_bytes(source, runtime, store,
                                             evidence_config_payload=config, input_bytes=inputs)


def _pointer_bytes(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_POINTER_BYTES:
        raise ValueError("Workspace pointer exceeds byte budget")
    return raw


def publish_workspace(pointer, *, generation, current, baseline=None, runtime=None, schema=SCHEMA,
                      evidence_inputs=None):
    """Publish validated immutable local inputs; this is not remote provenance."""
    pointer = Path(pointer).absolute()
    base = pointer.parent
    if schema not in (SCHEMA, SCHEMA_V2):
        raise ValueError("Unsupported workspace schema")
    if evidence_inputs is not None and not isinstance(evidence_inputs, (str, os.PathLike)):
        raise ValueError("Evidence inputs configuration must be a path")
    if schema == SCHEMA and evidence_inputs is not None:
        raise ValueError("v1 workspace cannot publish evidence inputs")
    if not isinstance(generation, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", generation):
        raise ValueError("Invalid generation")
    capture = _Capture(base) if schema == SCHEMA_V2 else None
    def entry(path, limit=MAX_INPUT_BYTES):
        if capture is not None:
            return capture.entry(path, limit)
        if path is None:
            return None
        path = Path(path).absolute()
        try:
            name = path.relative_to(base).as_posix()
        except ValueError as error:
            raise ValueError("Workspace inputs must share publication directory") from error
        value = {"path": name, "sha256": hashlib.sha256(_read(path, MAX_INPUT_BYTES)).hexdigest()}
        _entry(base, value)
        return value
    value = {"schema": schema, "generation": generation, "current": entry(current),
             "baseline": entry(baseline), "runtime": entry(runtime, MAX_CONFIG_BYTES)}
    if value["current"] is None:
        raise ValueError("Current source snapshot required")
    if schema == SCHEMA_V2:
        value["evidenceInputs"] = None
        if evidence_inputs is not None:
            config_entry = entry(evidence_inputs, MAX_CONFIG_BYTES)
            config = capture.verify(config_entry, MAX_CONFIG_BYTES)
            parent = PurePosixPath(config_entry["path"]).parent
            dependencies = []
            for name in EvidenceInputsWorkspace.evidence_input_paths(config):
                dependencies.append(entry(base / parent / name, MAX_EVIDENCE_BYTES))
            value["evidenceInputs"] = {"config": config_entry, "dependencies": dependencies}
        _v2_workspace(base, value, capture=capture)
    else:
        SourceRuntimeWorkspace(SourceWorkspace(current, baseline), runtime)
    raw = _pointer_bytes(value)
    if pointer.exists():
        try:
            prior = _pointer_value(_read(pointer, MAX_POINTER_BYTES))
        except ValueError:
            prior = None
        if isinstance(prior, dict) and prior.get("generation") == generation and prior != value:
            raise ValueError("Generation cannot be reused with different inputs")
    fd, temporary = tempfile.mkstemp(prefix=".workspace-", dir=base)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, pointer)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return value


class LiveSourceWorkspace:
    def __init__(self, pointer, store=None, evidence_inputs_config=None):
        self.pointer = Path(pointer).absolute()
        self.store = store
        self.evidence_inputs_config = evidence_inputs_config
        self._evidence_bindings = EvidenceInputsWorkspace._load_evidence_config(evidence_inputs_config)
        self._lock = threading.Lock()
        self._workspace = None
        self._digest = None
        self._generation = None
        self._seen = {}
        self._status = "NOT_LOADED"
        self._get()

    def _get(self):
        with self._lock:
            try:
                raw = _read(self.pointer, MAX_POINTER_BYTES)
                digest = hashlib.sha256(raw).hexdigest()
                value = _pointer_value(raw)
                schema = value["schema"]
                if schema == SCHEMA_V2 and self.evidence_inputs_config is not None:
                    raise ValueError("v2 workspace owns evidence inputs")
                if digest != self._digest or schema == SCHEMA_V2:
                    generation = value["generation"]
                    content_digest = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                    if generation in self._seen and self._seen[generation] != content_digest:
                        raise ValueError("Generation was reused")
                    base = self.pointer.parent
                    if schema == SCHEMA_V2:
                        workspace = _v2_workspace(base, value, self.store)
                    else:
                        current = _entry(base, value["current"])
                        baseline = _entry(base, value["baseline"]) if value["baseline"] is not None else None
                        runtime = _entry(base, value["runtime"]) if value["runtime"] is not None else None
                        workspace = EvidenceInputsWorkspace(SourceWorkspace(current, baseline), runtime, self.store,
                                                            evidence_bindings=self._evidence_bindings)
                    self._workspace, self._generation, self._digest = workspace, generation, digest
                    self._seen[generation] = content_digest
                    # A local session keeps at most 128 generation identities.
                    if len(self._seen) > 128:
                        del self._seen[next(iter(self._seen))]
                self._status = "CURRENT"
            except (OSError, ValueError, KeyError, TypeError):
                if self._workspace is None:
                    raise ValueError("No valid workspace generation available") from None
                self._status = "STALE"
            return self._workspace, {"generation": self._generation, "status": self._status,
                                     "reasons": ["WORKSPACE_UPDATE_REJECTED"] if self._status == "STALE" else []}

    def _call(self, name, params, **kwargs):
        workspace, status = self._get()
        params = dict(params)
        selected = params.pop("workspace_generation", None)
        if selected is not None and selected != status["generation"]:
            raise VersionMismatch("Workspace generation changed; reload source summary")
        result = getattr(workspace, name)(params, **kwargs)
        return {**result, "workspaceGeneration": status["generation"], "workspaceStatus": status}

    def summary(self, params):
        return self._call("summary", params)

    def pipeline_status(self, params):
        if params:
            raise ValueError("Unsupported query field")
        return self._get()[1]

    def runtime_trace_bounded(self, params, max_spans=100):
        """Keep the bounded runtime seam generation-pinned through live reloads."""
        return self._call("runtime_trace_bounded", params, max_spans=max_spans)

    def __getattr__(self, name):
        if name not in METHODS:
            raise AttributeError(name)
        return lambda params: self._call(name, params)
