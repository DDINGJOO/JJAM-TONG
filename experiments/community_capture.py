"""Crash-safe, bounded Docker-log capture for the synthetic community fixture.

Capture checks the bounded pending window against its Docker input, including
lines appended during replay. TraceIngest consumes verified bytes with the
original file cursors. From the repository root, exercise the collector CLI,
supervisor CLI, public HTTP handler and archive API with local doubles:
    python3 -B -m unittest -v experiments.test_community_capture_continuity
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager, nullcontext
from copy import copy
from dataclasses import dataclass
import datetime
import fcntl
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import selectors
import subprocess
import time

from jjamtong.platform.evidence.contracts import SnapshotRef

ACTIVE_BYTES = 128 * 1024 * 1024
READ_BYTES = 32 * 1024 * 1024
RETAINED_BYTES = 512 * 1024 * 1024
MAX_RETAINED_BYTES = 8 * 1024 ** 3
MESSAGE_BYTES = 1024 * 1024
MESSAGE_SPANS = 800
LOOKBACK_SECONDS = 120
DOCKER_TIMEOUT_SECONDS = 20
MIN_DOCKER_LOG_TIMEOUT_SECONDS = 1
MAX_DOCKER_LOG_TIMEOUT_SECONDS = 120
MAX_HISTORY = 64
MAX_DIGESTS = 1024
DOCKER_WINDOW_SECONDS = 3600
MIN_DOCKER_WINDOW_SECONDS = 1
MAX_DOCKER_WINDOW_SECONDS = 86400
DOCKER_WINDOW_ATTEMPTS = 8
DOCKER_WINDOW_TIMEOUT_SECONDS = 45
READER_CONTRACT = "docker-resource-jsonl.v2"
CAPTURE_LOCK_FD = "JJAMTONG_CAPTURE_LOCK_FD"
CAPTURE_WORK_FD = "JJAMTONG_CAPTURE_WORK_FD"
CAPTURE_CONFIGURATION = "JJAMTONG_CAPTURE_CONFIGURATION"


def _now(): return datetime.datetime.now(datetime.timezone.utc)


def _stamp(value): return value.astimezone(datetime.timezone.utc).isoformat()


def _load(path):
    if not path.exists(): return {"schema": "jjamtong.local-log-capture.v1", "modules": {}}
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get('schema') != 'jjamtong.local-log-capture.v1' or not isinstance(data.get('modules'), dict):
        raise ValueError('CAPTURE_STATE_INVALID')
    return data


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True); stream.write("\n")
        stream.flush(); os.fsync(stream.fileno())
    temporary.replace(path)
    directory = os.open(path.parent, os.O_RDONLY)
    try: os.fsync(directory)
    finally: os.close(directory)


def _open_capture_lock(path, inherited_fd):
    if inherited_fd is None:
        return path.open("a")
    try:
        fd = int(inherited_fd)
        if fd < 3 or not os.path.samestat(os.fstat(fd), path.stat()):
            raise ValueError("Wrong capture lock file")
        os.set_inheritable(fd, False)
        return os.fdopen(fd, "a")
    except (OSError, ValueError, OverflowError):
        raise RuntimeError("CAPTURE_LOCK_HANDOFF_INVALID") from None


@contextmanager
def _capture_lock(output, inherited_fd=None):
    with _open_capture_lock(output / "capture.lock", inherited_fd) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("CAPTURE_ALREADY_RUNNING") from None
        # Closing only this descriptor keeps the supervisor's lock held.
        yield lock.fileno()


def _docker_command(host=None):
    return ["docker"] if host is None else ["docker", "--host", host]


def _compose_command(state, docker_host):
    return _docker_command(docker_host) + ["compose", "-f", "-", "--project-directory", str(state)]


def _resolve_docker_host(env, pass_fds):
    # Ask the CLI which endpoint its environment and current context select.
    result = subprocess.run(["docker", "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"],
                            capture_output=True, check=True, env=env, timeout=DOCKER_TIMEOUT_SECONDS,
                            pass_fds=pass_fds)
    host = json.loads(result.stdout)
    if not isinstance(host, str) or not host.startswith("unix:///") or host == "unix:///" or "\0" in host:
        raise ValueError("Expected an absolute Docker Unix socket address")
    return "unix://" + str(Path(host[len("unix://"):]).resolve())


class _CaptureConfigurationChanged(ValueError):
    def __init__(self):
        super().__init__("CAPTURE_CONFIGURATION_CHANGED")


class _CaptureConfigurationUnverified(ValueError):
    def __init__(self):
        super().__init__("CAPTURE_CONFIGURATION_UNVERIFIED")


def _recorded_configuration(output, data):
    if "configuration" in data:
        configuration = data["configuration"]
        if isinstance(configuration, str):
            parts = configuration.split(":")
            if len(parts) == 4 and all(len(part) == 64 and set(part) <= set("0123456789abcdef")
                                       for part in parts):
                return configuration
        raise _CaptureConfigurationUnverified()
    if (data["modules"] or any(output.glob("*-resource-spans.jsonl"))
            or any(output.glob("*-resource-spans-*.jsonl"))):
        raise _CaptureConfigurationUnverified()
    return None


def _docker_engine(docker_host, *, env=None, pass_fds=()):
    try:
        result = subprocess.run(_docker_command(docker_host) + ["info", "--format", "{{json .ID}}"],
                                capture_output=True, check=True, env=env,
                                timeout=DOCKER_TIMEOUT_SECONDS, pass_fds=pass_fds)
        engine = json.loads(result.stdout)
        if (not isinstance(engine, str) or not 0 < len(engine) <= 256
                or not engine.isprintable() or engine != engine.strip()):
            raise ValueError("Invalid Docker Engine ID")
        return hashlib.sha256(engine.encode()).hexdigest()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("CAPTURE_CONFIGURATION_UNAVAILABLE") from None


def _checked_configuration(state, pages, telemetry, compose, expected, *, env=None, pass_fds=()):
    metadata = json.dumps([str(state), pages, telemetry], sort_keys=True).encode()
    file_id = hashlib.sha256(metadata + b"\n" + compose).hexdigest()
    if expected is not None and file_id != expected.partition(":")[0]:
        raise _CaptureConfigurationChanged()

    try:
        docker_host = _resolve_docker_host(env, pass_fds)
        host_id = hashlib.sha256(docker_host.encode()).hexdigest()
        prefix = f"{file_id}:{host_id}:"
        if expected is not None and not expected.startswith(prefix):
            raise _CaptureConfigurationChanged()

        # Compose interprets .env, interpolation and referenced files. Compare its
        # resolved model for the watched services instead of parsing its inputs here.
        result = subprocess.run(
            _compose_command(state, docker_host) + ["config", "--format", "json", "--", *pages],
            input=compose, capture_output=True, check=True, env=env,
            timeout=DOCKER_TIMEOUT_SECONDS, pass_fds=pass_fds,
        )
        model = json.loads(result.stdout)
        name, services = model["name"], model["services"]
        if (not isinstance(name, str) or not name or not isinstance(services, dict)
                or pages.keys() - services.keys()):
            raise ValueError("Invalid Compose project or services")
    except _CaptureConfigurationChanged:
        raise
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        raise RuntimeError("CAPTURE_CONFIGURATION_UNAVAILABLE") from None
    resolved_id = hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest()
    prefix += resolved_id + ":"
    if expected is not None and not expected.startswith(prefix):
        raise _CaptureConfigurationChanged()
    engine = _docker_engine(docker_host, env=env, pass_fds=pass_fds)
    configuration = prefix + engine
    if expected is not None and configuration != expected:
        raise _CaptureConfigurationChanged()
    return configuration, name, docker_host, engine


def _span_count(item):
    scopes = item.get("scopeSpans")
    if not isinstance(scopes, list): return None
    total = 0
    for scope in scopes:
        if not isinstance(scope, dict) or not isinstance(scope.get("spans", []), list): return None
        total += len(scope["spans"])
    return total


def _docker_messages(raw):
    for line in raw.splitlines():
        start = line.find(b"{")
        if start < 0:
            continue
        payload = line[start:]
        if len(payload) > MESSAGE_BYTES:
            yield None
            continue
        try:
            item = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            yield None
            continue
        count = _span_count(item) if isinstance(item, dict) and "resource" in item else None
        if count is None or count > MESSAGE_SPANS:
            yield None
            continue
        yield payload, count, hashlib.sha256(payload).hexdigest()


def _replay_stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _saved_ingest_proof(segment):
    proof = segment.get("ingestProof")
    if isinstance(proof, dict):
        stamp, digest = proof.get("stat"), proof.get("sha256")
        if (isinstance(stamp, list) and len(stamp) == 5
                and all(type(value) is int for value in stamp) and 0 <= stamp[2] <= MAX_RETAINED_BYTES
                and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
            return stamp, digest
    return None


def _check_segment_stamp(path, stamp):
    try:
        if _replay_stamp(path.stat()) == stamp:
            return
    except FileNotFoundError:
        pass
    raise RuntimeError("CAPTURE_SEGMENT_CHANGED")


def _measure_segment(path, stamp, proof):
    """Measure a stable path and verify previously bound bytes before extending it."""
    size = stamp[2]
    prefix_size = proof[0][2] if proof else 0
    if size > MAX_RETAINED_BYTES:
        raise RuntimeError("CAPTURE_SEGMENT_PROOF_LIMIT")
    if proof and (proof[0][:2] != list(stamp[:2]) or prefix_size > size):
        raise RuntimeError("CAPTURE_SEGMENT_CHANGED")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if _replay_stamp(os.fstat(stream.fileno())) != stamp:
            raise RuntimeError("CAPTURE_SEGMENT_CHANGED")
        for end in (prefix_size, size):
            remaining = end - stream.tell()
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise RuntimeError("CAPTURE_SEGMENT_CHANGED")
                digest.update(chunk)
                remaining -= len(chunk)
            if proof and end == prefix_size and digest.hexdigest() != proof[1]:
                raise RuntimeError("CAPTURE_SEGMENT_CHANGED")
        if _replay_stamp(os.fstat(stream.fileno())) != stamp:
            raise RuntimeError("CAPTURE_SEGMENT_CHANGED")
    _check_segment_stamp(path, stamp)
    return digest.hexdigest()


@dataclass
class _OpenSegment:
    stream: object

    def open(self, mode):
        return nullcontext(self.stream)


@dataclass
class _ReplaySegment:
    path: Path
    start: int
    data: bytearray
    stamp: tuple | None

    def check(self):
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            stat = None
        current = _replay_stamp(stat) if stat is not None else None
        if current != self.stamp:
            raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
        return stat

    def open(self, mode):
        return BytesIO(self.data)

    def complete_lines(self, reader, offset):
        if not self.start <= offset <= self.start + len(self.data):
            raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
        lines, end, size, reasons = reader(self, offset - self.start)
        return lines, end + self.start, size, reasons

    def preflight(self):
        self.check()
        try:
            with self.path.open("rb") as stream:
                if _replay_stamp(os.fstat(stream.fileno())) != self.stamp:
                    raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
                stream.seek(self.start)
                if stream.read(len(self.data)) != self.data:
                    raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
        except FileNotFoundError:
            raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED") from None
        self.check()

    def append(self, raw, stat):
        stamp = _replay_stamp(stat)
        if (stamp[2] != self.start + len(self.data) + len(raw)
                or (self.stamp is not None and stamp[:2] != self.stamp[:2])):
            raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
        self.data.extend(raw)
        self.stamp = stamp

    def acknowledge(self):
        self.start += len(self.data)
        self.data.clear()


class Capture:
    def __init__(self, output, state, store, telemetry, retained_bytes=None,
                 docker_log_timeout_seconds=None, docker_window_seconds=None):
        self.output, self.state_dir, self.store, self.telemetry = Path(output), Path(state), store, telemetry
        self.retained_bytes = RETAINED_BYTES if retained_bytes is None else retained_bytes
        if type(self.retained_bytes) is not int or not 1 <= self.retained_bytes <= MAX_RETAINED_BYTES:
            raise ValueError('CAPTURE_RETENTION_BUDGET_INVALID')
        self.docker_log_timeout_seconds = (DOCKER_TIMEOUT_SECONDS if docker_log_timeout_seconds is None
                                           else docker_log_timeout_seconds)
        if (type(self.docker_log_timeout_seconds) is not int
                or not MIN_DOCKER_LOG_TIMEOUT_SECONDS <= self.docker_log_timeout_seconds <= MAX_DOCKER_LOG_TIMEOUT_SECONDS):
            raise ValueError('CAPTURE_DOCKER_LOG_TIMEOUT_INVALID')
        self.docker_window_seconds = DOCKER_WINDOW_SECONDS if docker_window_seconds is None else docker_window_seconds
        self.grow_empty_windows = docker_window_seconds is not None
        if (type(self.docker_window_seconds) is not int
                or not MIN_DOCKER_WINDOW_SECONDS <= self.docker_window_seconds <= MAX_DOCKER_WINDOW_SECONDS):
            raise ValueError('CAPTURE_DOCKER_WINDOW_INVALID')
        self.path, self.data = self.output / "capture-state.json", _load(self.output / "capture-state.json")
        self._compose = None
        self._compose_project = None
        self._docker_host = None
        self._engine = None
        self._work_fds = ()

    def _module(self, module):
        return self.data["modules"].setdefault(module, {"segments": [], "recentDigests": [], "history": [], "failureCount": 0})

    def _persist(self): _save(self.path, self.data)

    def _status(self, module, **values):
        record = self._module(module); record["heartbeatAt"] = _stamp(_now()); record.update(values); self._persist()

    def _binding(self, page, module):
        return {"tenant": page["tenant"], "sourceId": page["sourceId"], "runId": page["ref"]["runId"],
                "indexSha256": page["ref"]["indexSha256"], "telemetryConfigSha256": self.telemetry[module]["sha256"]}

    def _check_binding(self, module, page):
        record, binding = self._module(module), self._binding(page, module)
        if record.get("binding") not in (None, binding): raise RuntimeError("SOURCE_BINDING_MISMATCH")
        if record.get("binding") is None: record["binding"] = binding; self._persist()

    def _reader_provenance(self, module):
        record = self._module(module)
        segments = self._segments(module)
        previous = record.get("reader")
        current = previous and previous.get("contract") == READER_CONTRACT
        observed = _stamp(_now())
        # The old reader did not record its version. Neither parsing success nor
        # a subsequent quiet poll can establish that those attributes are intact.
        if (any(not segment.get("readerGeneration") for segment in segments)
                or (not current and (previous or record.get("dockerCursor") or segments or record.get("history")))):
            record.setdefault("historicalIntegrity", {
                "status": "UNVERIFIED", "reason": "PRIOR_READER_PROVENANCE_UNKNOWN",
                "observedAt": observed, "affectedFrom": None,
                "priorObservationUntil": record.get("dockerCursor"),
            })
        if current:
            self._persist()
            return
        record["reader"] = {"contract": READER_CONTRACT, "transportTimestamps": False,
                            "observedAt": observed,
                            "generation": hashlib.sha256(json.dumps({"binding": record.get("binding"),
                                "contract": READER_CONTRACT, "observedAt": observed}, sort_keys=True).encode()).hexdigest()}
        self._persist()

    def _container(self, module):
        if self._compose is None:
            command = ["docker", "compose", "-f", str(self.state_dir / "compose.json")]
        else:
            # Keep Compose's lookup behavior while fixing the project selected
            # by the verified model, even if .env changes during this attempt.
            command = _compose_command(self.state_dir, self._docker_host) + ["--project-name", self._compose_project]
        try:
            result = subprocess.run(command + ["ps", "-q", "--", module],
                                    input=self._compose, capture_output=True, check=True,
                                    timeout=DOCKER_TIMEOUT_SECONDS, pass_fds=self._work_fds)
        except subprocess.SubprocessError:
            if self._docker_host is None:
                raise
            # The subprocess error includes the socket address in its command.
            raise RuntimeError("DOCKER_CONTAINER_LOOKUP_FAILED") from None
        container = result.stdout.decode().strip()
        if not container: raise RuntimeError("CONTAINER_ABSENT:" + module)
        return container

    def _check_engine(self):
        if self._docker_host is None:
            return
        engine = _docker_engine(self._docker_host, pass_fds=self._work_fds)
        if engine != self._engine:
            raise _CaptureConfigurationChanged()

    @staticmethod
    def _stop(process):
        if process.poll() is None: process.kill()
        process.wait()

    def _docker_logs(self, container, since, until, timeout=None):
        """Bound Docker stdout+stderr together; never ``--tail`` or expose error text."""
        # Display timestamps can be inserted between Docker partial log entries
        # inside one long JSON message. Keep payload bytes intact; the daemon
        # still applies the explicit since/until time filters.
        args = _docker_command(self._docker_host) + ["logs", "--since", since, "--until", until, container]
        process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   pass_fds=self._work_fds)
        assert process.stdout is not None
        output, deadline, selector = bytearray(), time.monotonic() + (self.docker_log_timeout_seconds if timeout is None else timeout), selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0: self._stop(process); raise RuntimeError("DOCKER_LOG_TIMEOUT")
                events = selector.select(remaining)
                if not events and process.poll() is not None: break
                for key, _ in events:
                    # Keep reading one byte after the cap so a full buffer cannot
                    # be mistaken for EOF while stderr remains unread.
                    chunk = os.read(key.fileobj.fileno(), min(65536, max(1, READ_BYTES - len(output) + 1)))
                    if not chunk: selector.unregister(key.fileobj); continue
                    output.extend(chunk)
                    if len(output) > READ_BYTES: self._stop(process); raise RuntimeError("DOCKER_LOG_OUTPUT_LIMIT")
            code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            self._stop(process); raise RuntimeError("DOCKER_LOG_TIMEOUT")
        finally:
            selector.close(); process.stdout.close()
        if code: raise RuntimeError("DOCKER_LOG_FAILED")
        return bytes(output)

    def _docker_window(self, module, container, since, now, replay_until=None):
        """Read one complete, earliest bounded interval, never a tail prefix.

        The returned end is the only candidate cursor. Smaller intervals are
        persisted as retry configuration, not as an acknowledgement of input.
        """
        if since > now or (replay_until is not None and replay_until > now):
            raise RuntimeError('DOCKER_CURSOR_IN_FUTURE')
        if replay_until is not None:
            if not since <= replay_until <= since + datetime.timedelta(seconds=self.docker_window_seconds):
                raise RuntimeError('CAPTURE_REPLAY_WINDOW_EXCEEDS_LIMIT')
        record = self._module(module)
        seconds = record.get('dockerWindowSeconds', self.docker_window_seconds)
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= MAX_DOCKER_WINDOW_SECONDS:
            raise RuntimeError('CAPTURE_WINDOW_INVALID')
        if seconds > self.docker_window_seconds:
            seconds = self.docker_window_seconds
            record['dockerWindowSeconds'] = seconds
            self._persist()
        until = replay_until if replay_until is not None else min(now, since + datetime.timedelta(seconds=seconds))
        deadline = time.monotonic() + max(DOCKER_WINDOW_TIMEOUT_SECONDS, self.docker_log_timeout_seconds + 5)
        for attempt in range(1, DOCKER_WINDOW_ATTEMPTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('DOCKER_WINDOW_TIME_LIMIT')
            try:
                raw = self._docker_logs(container, _stamp(since), _stamp(until),
                                        timeout=min(self.docker_log_timeout_seconds, remaining))
            except RuntimeError as error:
                if str(error) != 'DOCKER_LOG_OUTPUT_LIMIT' or replay_until is not None:
                    raise
                smaller = since + (until - since) / 2
                if smaller <= since:
                    raise RuntimeError('DOCKER_TIMESTAMP_DENSITY_LIMIT') from None
                until = smaller
                record['dockerWindowSeconds'] = (until - since).total_seconds()
                self._persist()
                continue
            # The CLI reconnects to the socket for each command.
            self._check_engine()
            record['dockerRead'] = {'from': _stamp(since), 'until': _stamp(until), 'bytes': len(raw),
                                    'attempts': attempt, 'lagSeconds': max(0, (now - until).total_seconds()),
                                    'readTimeoutSeconds': self.docker_log_timeout_seconds,
                                    'maximumWindowSeconds': self.docker_window_seconds,
                                    'windowSeconds': (until - since).total_seconds()}
            if self.grow_empty_windows and replay_until is None and not raw and until < now:
                record['dockerWindowSeconds'] = min(self.docker_window_seconds, (until - since).total_seconds() * 2)
            return _stamp(until), raw
        raise RuntimeError('DOCKER_WINDOW_RETRY_LIMIT')

    def _segments(self, module):
        record = self._module(module); legacy = self.output / (module + "-resource-spans.jsonl")
        if legacy.exists() and not any(item["path"] == legacy.name for item in record["segments"]):
            record["segments"].append({"path": legacy.name, "kind": "legacy", "confirmed": False}); self._persist()
        return record["segments"]

    def _segment(self, module, path): return next(item for item in self._segments(module) if item["path"] == path.name)

    def _recover_interrupted_appends(self, module):
        """Confirm a complete write or retry an intent that wrote no bytes."""
        record = self._module(module)
        for segment in self._segments(module):
            if not segment.get("appendPending"):
                continue
            intent = segment.get("pendingAppend")
            replay = record.get("dockerReplay", {}).get("segments", {}).get(segment["path"])
            path = self.output / segment["path"]
            if intent is None and replay is None and "configuration" not in self.data:
                # Older callers of the unconfigured Python adapter have only
                # the boolean marker. Retain the historical coverage warning.
                recent = deque(record["recentDigests"], maxlen=MAX_DIGESTS)
                if path.exists():
                    with path.open("rb") as stream:
                        if os.fstat(stream.fileno()).st_size > ACTIVE_BYTES:
                            raise RuntimeError("CAPTURE_APPEND_UNVERIFIED")
                        for raw in iter(lambda: stream.readline(MESSAGE_BYTES + 1), b""):
                            if not raw.endswith(b"\n"):
                                raise RuntimeError("CAPTURE_APPEND_UNVERIFIED")
                            recent.append(hashlib.sha256(raw[:-1]).hexdigest())
                record["recentDigests"] = list(recent)
                reasons = record.get("coverageReasons", [])
                record["coverageReasons"] = sorted(set(reasons + ["PRIOR_APPEND_PROVENANCE_UNKNOWN"]))[:MAX_HISTORY]
                segment["appendPending"] = False
                self._persist()
                continue
            if intent is None or replay is None:
                raise RuntimeError("CAPTURE_APPEND_UNVERIFIED")
            offset = replay["end"]
            try:
                with path.open("rb") as stream:
                    stat = os.fstat(stream.fileno())
                    size = stat.st_size
                    if "fileId" in replay and replay["fileId"] != [stat.st_dev, stat.st_ino]:
                        raise RuntimeError("CAPTURE_APPEND_UNVERIFIED")
                    if size != offset:
                        if size != offset + intent["bytes"]:
                            raise RuntimeError("CAPTURE_APPEND_UNVERIFIED")
                        stream.seek(offset)
                        raw = stream.read(intent["bytes"])
                        if not raw.endswith(b"\n") or hashlib.sha256(raw[:-1]).hexdigest() != intent["digest"]:
                            raise RuntimeError("CAPTURE_APPEND_UNVERIFIED")
                        os.fsync(stream.fileno())
                        self._complete_append(segment, replay, intent, stat)
            except FileNotFoundError:
                if offset:
                    raise RuntimeError("CAPTURE_APPEND_UNVERIFIED") from None
            segment.pop("pendingAppend")
            segment["appendPending"] = False
            self._persist()

    def _replay_segments(self, module, replay):
        """Pin the durable suffixes of the unconfirmed Docker window in memory."""
        snapshots = {}
        remaining = READ_BYTES + 1  # A final Docker line may have no newline.
        extents = replay["segments"]
        names = [segment["path"] for segment in self._segments(module) if segment["path"] in extents]
        if set(names) != extents.keys():
            raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
        for name in names:
            extent = extents[name]
            start, end = extent["start"], extent["end"]
            path = self.output / name
            stamp, data = None, b""
            try:
                with path.open("rb") as stream:
                    stamp = _replay_stamp(os.fstat(stream.fileno()))
                    if (stamp[2] != end or not 0 <= start <= end or end - start > remaining
                            or (end and extent.get("fileId") != list(stamp[:2]))):
                        raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
                    stream.seek(start)
                    data = stream.read(end - start)
                    if len(data) != end - start or _replay_stamp(os.fstat(stream.fileno())) != stamp:
                        raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
            except FileNotFoundError:
                if start != 0 or end != 0 or "fileId" in extent:
                    raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED") from None
            snapshots[name] = _ReplaySegment(path, start, bytearray(data), stamp)
            remaining -= len(data)
        return snapshots

    @staticmethod
    def _replay_digests(snapshots):
        for snapshot in snapshots.values():
            with snapshot.open("rb") as stream:
                while raw := stream.readline(MESSAGE_BYTES + 1):
                    if not raw.endswith(b"\n"):
                        raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
                    yield hashlib.sha256(raw[:-1]).hexdigest()

    @staticmethod
    def _verify_replay_prefix(messages, replayed, recent, recent_order):
        malformed = 0
        for expected in replayed:
            for message in messages:
                if message is None:
                    malformed += 1
                    continue
                _, _, digest = message
                if digest in recent:
                    continue
                if digest != expected:
                    raise RuntimeError("CAPTURE_REPLAY_INPUT_MISSING")
                recent.add(digest)
                recent_order.append(digest)
                break
            else:
                raise RuntimeError("CAPTURE_REPLAY_INPUT_MISSING")
        return malformed

    def _active(self, module, create=False):
        active = next((item for item in reversed(self._segments(module)) if item.get("kind") == "active"), None)
        if active: return self.output / active["path"]
        if not create: return None
        number = 1 + sum(item.get("kind") == "active" for item in self._segments(module))
        path = self.output / (module + "-resource-spans-%06d.jsonl" % number)
        self._segments(module).append({"path": path.name, "kind": "active", "confirmed": False,
                                       "acknowledged": False, "pendingSpans": 0,
                                       "readerGeneration": self._module(module).get("reader", {}).get("generation")})
        self._persist()  # durable before first raw append
        return path

    def _source_position(self, page, path, ref):
        if hasattr(self.store, "source_position"):
            return self.store.source_position(page["tenant"], page["sourceId"], path, ref)
        if not hasattr(self.store, "_connect") or not hasattr(self.store, "_cursor"):
            return None
        with self.store._connect() as conn:
            row = self.store._cursor(conn, page["tenant"], page["sourceId"], ref)
        if not row:
            return {"offset": 0, "observedSize": 0, "sameSource": False}
        stat = path.stat()
        return {"offset": int(row[2]), "observedSize": int(row[3]),
                "sameSource": (str(stat.st_dev), str(stat.st_ino)) == (str(row[0]), str(row[1])),
                "reasons": row[4]}

    def _ingest_segment(self, module, page, ref, path, snapshot, offset, stamp):
        store = self.store
        reader = getattr(store, "_complete_lines", None)
        if callable(reader):
            prepared = snapshot.complete_lines(reader, offset) if snapshot is not None else None

            def read_verified(requested_path, requested_offset):
                if requested_path != path or requested_offset != offset:
                    raise RuntimeError("SEGMENT_NOT_CONFIRMED")
                _check_segment_stamp(path, stamp)
                if prepared is not None:
                    return prepared
                with requested_path.open("rb") as stream:
                    if _replay_stamp(os.fstat(stream.fileno())) != stamp:
                        raise RuntimeError("CAPTURE_SEGMENT_CHANGED")
                    lines = reader(_OpenSegment(stream), requested_offset)
                    if _replay_stamp(os.fstat(stream.fileno())) != stamp:
                        raise RuntimeError("CAPTURE_SEGMENT_CHANGED")
                _check_segment_stamp(path, stamp)
                return lines

            store = copy(store)
            store._complete_lines = read_verified
        if snapshot is not None:
            snapshot.preflight()
        _check_segment_stamp(path, stamp)
        return store.ingest(page["tenant"], page["sourceId"], path, ref,
                            self.telemetry[module]["sha256"], max_batch_spans=MESSAGE_SPANS)

    def _confirm_segment(self, segment, stamp):
        segment.pop("backlog", None)
        segment.update(confirmed=True, acknowledged=True, pendingSpans=0, acknowledgedStat=list(stamp))
        self._persist()

    def _record_ingest_reasons(self, module, reasons):
        if reasons:
            record = self._module(module)
            for field in ("pollPartialReasons", "coverageReasons"):
                record[field] = sorted(set(record.get(field, []) + reasons))[:MAX_HISTORY]

    def _prepare_segment(self, segment, path, stamp, snapshot, position, proof):
        """Bind the entire file before a store call can commit any of it."""
        size = stamp[2]
        if (position is None or type(position.get("sameSource")) is not bool
                or type(position.get("offset")) is not int or type(position.get("observedSize")) is not int
                or not 0 <= position["offset"] <= position["observedSize"]):
            raise RuntimeError("SEGMENT_NOT_CONFIRMED")
        offset = position["offset"] if position["sameSource"] else 0
        prefix_size = proof[0][2] if proof else 0
        if (offset > prefix_size
                or (position["sameSource"] and position["observedSize"] > prefix_size)
                or (proof is None and ("ingestProof" in segment or "acknowledgedStat" in segment
                                       or segment.get("confirmed") or segment.get("acknowledged")
                                       or "lastIngest" in segment or "backlog" in segment))):
            raise RuntimeError("CAPTURE_SEGMENT_PROOF_MISSING")
        if ((snapshot is not None and snapshot.start > prefix_size)
                or (proof is not None and size > prefix_size and snapshot is None)):
            raise RuntimeError("CAPTURE_SEGMENT_PROOF_MISSING")
        if snapshot is not None:
            snapshot.preflight()
        digest = _measure_segment(path, stamp, proof)
        if proof is None or prefix_size != size:
            segment["ingestProof"] = {"stat": list(stamp), "sha256": digest}
            self._persist()
        return offset

    def _drain(self, module, page, ref, snapshots):
        for snapshot in snapshots.values():
            snapshot.check()
        for segment in self._segments(module):
            path = self.output / segment["path"]
            snapshot = snapshots.get(path.name)
            if snapshot is not None:
                stat = snapshot.check()
                if stat is None:
                    continue
            else:
                if not path.exists(): continue
                stat = path.stat()
            stamp = _replay_stamp(stat)
            proof = _saved_ingest_proof(segment)
            previous_ack = segment.get("acknowledgedStat")
            prior_confirmed = (proof is not None and isinstance(previous_ack, list) and len(previous_ack) == 5
                               and previous_ack[:3] == proof[0][:3] == list(stamp[:3])
                               and segment.get("appendPending", False) is False)
            if (prior_confirmed and segment.get("confirmed") is True and segment.get("acknowledged") is True
                    and type(segment.get("pendingSpans")) is int and segment["pendingSpans"] == 0
                    and previous_ack == list(stamp)):
                # The database has one current cursor per stream. Reopening
                # an acknowledged archive after switching would replay it.
                if "backlog" in segment:
                    # Older recovery left a stale backlog after acknowledgement.
                    self._confirm_segment(segment, stamp)
                if snapshot is not None:
                    snapshot.acknowledge()
                continue
            if segment.get("confirmed") or segment.get("acknowledged"):
                segment.update(confirmed=False, acknowledged=False)
                self._persist()
            if prior_confirmed:
                _measure_segment(path, stamp, proof)
                self._confirm_segment(segment, stamp)
                if snapshot is not None:
                    snapshot.acknowledge()
                continue
            position = self._source_position(page, path, ref)
            size = stamp[2]
            offset = self._prepare_segment(segment, path, stamp, snapshot, position, proof)
            if proof is not None and position["sameSource"] and offset == position["observedSize"] == size:
                # The cursor commits input coverage alongside the byte offset.
                reasons = position.get("reasons")
                if not isinstance(reasons, list) or any(not isinstance(reason, str) or not reason for reason in reasons):
                    raise RuntimeError("SEGMENT_NOT_CONFIRMED")
                if snapshot is not None:
                    snapshot.acknowledge()
                self._record_ingest_reasons(module, reasons)
                self._confirm_segment(segment, stamp)
                continue
            batch = self._ingest_segment(module, page, ref, path, snapshot, offset, stamp)
            source = batch.get("source", {})
            if snapshot is not None:
                snapshot.check()
            _check_segment_stamp(path, stamp)
            segment["lastIngest"] = batch
            unsafe = {"RECORD_SPAN_LIMIT", "RECORD_BYTE_LIMIT", "LINE_BYTE_LIMIT", "PARTIAL_LINE_BYTE_LIMIT"}
            if batch.get("status") == "REJECTED": raise RuntimeError("INGEST_REJECTED")
            if source.get("observedSize") != size:
                raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED" if snapshot is not None else "SEGMENT_NOT_CONFIRMED")
            if unsafe.intersection(batch.get("reasons", [])):
                raise RuntimeError("SEGMENT_NOT_CONFIRMED")
            offset = source.get("offset")
            if type(offset) is not int or not 0 <= offset <= size:
                raise RuntimeError("SEGMENT_NOT_CONFIRMED")
            if offset < size:
                pending = sorted({'BATCH_SPAN_LIMIT', 'BATCH_BYTE_LIMIT'}.intersection(batch.get('reasons', [])))
                no_progress = (position or {}).get('sameSource', True) and offset <= (position or {}).get('offset', 0)
                if not pending or no_progress:
                    raise RuntimeError("SEGMENT_NOT_CONFIRMED")
                segment.update(confirmed=False, acknowledged=False, pendingSpans=None,
                               backlog={"offset": offset, "observedSize": size,
                                        "remainingBytes": size - offset, "reason": pending[0]})
                self._module(module)['pollPartialReasons'] = pending
                self._persist()
                return False
            self._record_ingest_reasons(module, batch.get("reasons", []))
            self._confirm_segment(segment, stamp)
            if snapshot is not None:
                snapshot.acknowledge()
        for snapshot in snapshots.values():
            snapshot.check()
        return True

    def _retained_bytes(self, module):
        return sum((self.output / item["path"]).stat().st_size for item in self._segments(module)
                   if (self.output / item["path"]).exists())

    def _record_retention(self, module, used_bytes):
        self._module(module)["retention"] = {
            "usedBytes": used_bytes,
            "limitBytes": self.retained_bytes,
            "warningRemainingBytes": READ_BYTES,
            "observedAt": _stamp(_now()),
        }

    def _new_active(self, module):
        number = 1 + sum(item.get("kind") == "active" for item in self._segments(module))
        path = self.output / (module + "-resource-spans-%06d.jsonl" % number)
        self._segments(module).append({"path": path.name, "kind": "active", "confirmed": False,
                                       "acknowledged": False, "pendingSpans": 0,
                                       "readerGeneration": self._module(module).get("reader", {}).get("generation")})
        self._persist(); return path

    def _append(self, module, page, ref, payload, count, digest, snapshots):
        active = self._active(module, create=False)
        if active is not None and active.exists() and self._segment(module, active).get("pendingSpans", 0) + count > MESSAGE_SPANS:
            # Drain a <=800-span batch, then continue using this same raw file.
            if not self._drain(module, page, ref, snapshots):
                return False
        if active is not None and active.exists() and active.stat().st_size + len(payload) + 1 > ACTIVE_BYTES:
            if not self._drain(module, page, ref, snapshots):
                return False
            if not self._segment(module, active).get("acknowledged"): raise RuntimeError("ACTIVE_SEGMENT_UNACKNOWLEDGED")
            active = self._new_active(module)
        if active is None: active = self._active(module, create=True)
        used_bytes = self._retained_bytes(module)
        next_bytes = used_bytes + len(payload) + 1
        if next_bytes > self.retained_bytes:
            self._record_retention(module, used_bytes)
            raise RuntimeError("RAW_RETENTION_LIMIT: preserve raw files; ingest or archive them before retry")
        segment = self._segment(module, active)
        record = self._module(module)
        extents = record["dockerReplay"]["segments"]
        snapshot = snapshots.get(active.name)
        prior_stat = snapshot.check() if snapshot is not None else (active.stat() if active.exists() else None)
        offset = prior_stat.st_size if prior_stat is not None else 0
        extent = extents.setdefault(active.name, {"start": offset, "end": offset})
        file_id = [prior_stat.st_dev, prior_stat.st_ino] if prior_stat is not None else None
        if extent["end"] != offset or extent.get("fileId", file_id) != file_id:
            raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
        if file_id is not None:
            extent["fileId"] = file_id
        if sum(item["end"] - item["start"] for item in extents.values()) + len(payload) + 1 > READ_BYTES + 1:
            raise RuntimeError("CAPTURE_REPLAY_LIMIT")
        # The intent survives a crash before fsync. The extent advances only
        # after a complete line reaches disk, alongside the segment checkpoint.
        intent = {"digest": digest, "bytes": len(payload) + 1, "spans": count}
        segment.update(appendPending=True, pendingAppend=intent)
        self._persist()
        raw = payload + b"\n"
        with active.open("ab" if prior_stat is not None else "xb") as stream:
            if prior_stat is not None and _replay_stamp(os.fstat(stream.fileno())) != _replay_stamp(prior_stat):
                raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            stat = os.fstat(stream.fileno())
        if snapshot is None:
            stamp = _replay_stamp(prior_stat) if prior_stat is not None else None
            snapshot = snapshots[active.name] = _ReplaySegment(active, offset, bytearray(), stamp)
        snapshot.append(raw, stat)
        self._record_retention(module, next_bytes)
        self._complete_append(segment, extent, intent, stat)
        segment.pop("pendingAppend")
        segment["appendPending"] = False
        self._persist()
        return True

    @staticmethod
    def _complete_append(segment, extent, intent, stat):
        extent["end"] += intent["bytes"]
        extent["fileId"] = [stat.st_dev, stat.st_ino]
        segment.update(pendingSpans=segment.get("pendingSpans", 0) + intent["spans"],
                       acknowledged=False, confirmed=False)

    def poll_module(self, module, page):
        self._check_engine()
        record = self._module(module); self._check_binding(module, page); self._reader_provenance(module); self._recover_interrupted_appends(module)
        replay = record.get("dockerReplay")
        # Keep the prior cursor's overlap cache stable while this window is open.
        recent_order = deque(record.get("recentDigests", []), maxlen=MAX_DIGESTS)
        recent = set(recent_order)
        record.pop("retention", None)
        try:
            self._record_retention(module, self._retained_bytes(module))
        except OSError:
            # A failed quota observation must not invent available space.
            pass
        record["pollPartialReasons"] = []
        self._status(module, lastStatus="RUNNING", lastReason=None)
        ref = SnapshotRef(page["tenant"], page["ref"]["runId"], page["ref"]["indexSha256"])
        messages = None
        malformed = 0
        snapshots = {}
        if replay is not None:
            expected_input = replay.get("inputSha256")
            if not isinstance(expected_input, str):
                raise RuntimeError("CAPTURE_REPLAY_UNVERIFIED")
            snapshots = self._replay_segments(module, replay)
            # A live container change cannot authorize draining the old
            # window. Check its original container if a suffix reached disk.
            container = replay["container"] if any(item.data for item in snapshots.values()) else self._container(module)
            if container == replay["container"]:
                now = _now()
                since_at = datetime.datetime.fromisoformat(replay["from"])
                until, raw = self._docker_window(module, container, since_at, now,
                                                 replay_until=datetime.datetime.fromisoformat(replay["until"]))
                messages = _docker_messages(raw)
                malformed = self._verify_replay_prefix(messages, self._replay_digests(snapshots), recent, recent_order)
                if hashlib.sha256(raw).hexdigest() != expected_input:
                    raise RuntimeError("CAPTURE_REPLAY_INPUT_CHANGED")

        if not self._drain(module, page, ref, snapshots):
            pending = record.get('pollPartialReasons') or ['BATCH_SPAN_LIMIT']
            record.update(lastStatus="PARTIAL", lastReason=pending[0],
                          partialReasons=sorted(set(record.get("coverageReasons", []) + pending)))
            self._status(module, **record)
            return {"captureStatus": record["lastStatus"], "newResourceMessages": 0, "spans": 0,
                    "malformedOrBudgeted": 0, "dockerCursor": record.get("dockerCursor"),
                    "history": record["history"], "backlog": True}
        if messages is None:
            if replay is None:
                container = self._container(module)
            now, prior = _now(), record.get("dockerCursor")
            since_at = now - datetime.timedelta(seconds=LOOKBACK_SECONDS)
            if record.get("container") != container:
                record["history"] = (record["history"] + [{"status": "UNVERIFIED", "reason": "CONTAINER_RESTART_OR_BOOTSTRAP", "from": prior, "to": _stamp(since_at)}])[-MAX_HISTORY:]
            elif prior:
                since_at = datetime.datetime.fromisoformat(prior)
            until, raw = self._docker_window(module, container, since_at, now)
            if replay is not None:
                record["history"] = (record["history"] + [{"status": "UNVERIFIED",
                    "reason": "CAPTURE_REPLAY_CONTAINER_CHANGED", "from": replay["from"],
                    "to": replay["until"]}])[-MAX_HISTORY:]
            # Persist the full bounded response's identity before processing any
            # line, including those that never make it into a durable segment.
            record["dockerReplay"] = {"container": container, "from": _stamp(since_at),
                                      "until": until, "inputSha256": hashlib.sha256(raw).hexdigest(),
                                      "segments": {}}
            self._persist()
            snapshots.clear()
            messages = _docker_messages(raw)
        written, spans, pending_raw = 0, 0, False
        for message in messages:
            if message is None:
                malformed += 1
                continue
            payload, count, digest = message
            if digest in recent: continue
            if not self._append(module, page, ref, payload, count, digest, snapshots):
                pending_raw = True
                break
            recent.add(digest); recent_order.append(digest); written += 1; spans += count
        if not self._drain(module, page, ref, snapshots) or pending_raw:
            pending = record.get('pollPartialReasons') or ['BATCH_SPAN_LIMIT']
            record.update(lastStatus="PARTIAL", lastReason=pending[0],
                          partialReasons=sorted(set(record.get("coverageReasons", []) + pending)))
            self._status(module, **record)
            return {"captureStatus": record["lastStatus"], "newResourceMessages": written, "spans": spans,
                    "malformedOrBudgeted": malformed, "dockerCursor": record.get("dockerCursor"),
                    "history": record["history"], "backlog": True}
        if malformed:
            record['history'] = (record['history'] + [{'status': 'UNVERIFIED', 'reason': 'MALFORMED_OR_BUDGETED_INPUT',
                'from': _stamp(since_at), 'to': until, 'count': malformed}])[-MAX_HISTORY:]
        backlog = datetime.datetime.fromisoformat(until) < now
        partial = sorted(set(record.get("coverageReasons", []) + record.get("pollPartialReasons", []) +
                             (['DOCKER_BACKLOG_PENDING'] if backlog else []) +
                             (["MALFORMED_OR_BUDGETED_INPUT"] if malformed else [])))
        record.update(container=container, dockerCursor=until, lastStatus="PARTIAL" if partial else "CURRENT",
                      lastReason=partial[0] if partial else None, partialReasons=partial, failureCount=0)
        record["recentDigests"] = list(recent_order)
        record.pop("dockerReplay")
        self._status(module, **record)
        return {"captureStatus": record["lastStatus"], "newResourceMessages": written, "spans": spans,
                "malformedOrBudgeted": malformed, "dockerCursor": until, "history": record["history"],
                "backlog": backlog, 'dockerRead': record.get('dockerRead')}

    def watch(self, pages, once=False, interval=3):
        with _capture_lock(self.output, os.environ.pop(CAPTURE_LOCK_FD, None)):
            if not isinstance(pages, dict) or not pages:
                raise ValueError("CAPTURE_PAGES_INVALID")
            # Another watcher may have advanced the cursor before we took ownership.
            self.data = _load(self.path)
            expected = os.environ.pop(CAPTURE_CONFIGURATION, None)
            # The CLI always has an integration receipt. Unconfigured Python
            # adapters can supply their own source methods.
            if expected is None and not (self.output / "integration.json").exists() and "configuration" not in self.data:
                return self._watch(pages, once, interval)
            recorded = _recorded_configuration(self.output, self.data)
            if expected is not None and recorded is not None and expected != recorded:
                raise _CaptureConfigurationChanged()
            state = self.state_dir.resolve()
            compose = (state / "compose.json").read_bytes()
            work_pipe = (os.fdopen(int(os.environ.pop(CAPTURE_WORK_FD)), "wb")
                         if expected is not None else nullcontext())
            with work_pipe as work:
                work_fds = ()
                if work is not None:
                    os.set_inheritable(work.fileno(), False)
                    work_fds = (work.fileno(),)
                configuration, project, docker_host, engine = _checked_configuration(
                    state, pages, self.telemetry, compose, expected or recorded, pass_fds=work_fds,
                )
                self.data["configuration"] = configuration
                self.state_dir = state
                self._compose = compose
                self._compose_project = project
                self._docker_host = docker_host
                self._engine = engine
                self._work_fds = work_fds
                try:
                    return self._watch(pages, once, interval)
                finally:
                    self._compose = None
                    self._compose_project = None
                    self._docker_host = None
                    self._engine = None
                    self._work_fds = ()

    def _watch(self, pages, once=False, interval=3):
        while True:
            report = {"at": _stamp(_now()), "modules": {}}
            for module, page in pages.items():
                try: report["modules"][module] = self.poll_module(module, page)
                except Exception as error:
                    record = self._module(module); failures = record.get("failureCount", 0) + 1
                    self._status(module, lastStatus="FAILED", lastReason=str(error), failureCount=failures,
                                 retryAfterSeconds=min(60, 2 ** min(failures, 6)))
                    report["modules"][module] = {"captureStatus": "FAILED", "reason": str(error)}
                    if once: raise
            _save(self.output / "ingest-latest.json", report)
            if once: return report
            time.sleep(min(60, max(interval, max((self._module(name).get("failureCount", 0) for name in pages), default=0))))
