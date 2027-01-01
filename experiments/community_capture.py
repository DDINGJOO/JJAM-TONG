"""Crash-safe, bounded Docker-log capture for the synthetic community fixture."""
from contextlib import contextmanager
import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import selectors
import subprocess
import time

from jjamtong.platform.evidence.contracts import SnapshotRef

ACTIVE_BYTES = 128 * 1024 * 1024
READ_BYTES = 32 * 1024 * 1024
RETAINED_BYTES = 512 * 1024 * 1024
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
    configuration = prefix + resolved_id
    if expected is not None and configuration != expected:
        raise _CaptureConfigurationChanged()
    return configuration, name, docker_host


def _span_count(item):
    scopes = item.get("scopeSpans")
    if not isinstance(scopes, list): return None
    total = 0
    for scope in scopes:
        if not isinstance(scope, dict) or not isinstance(scope.get("spans", []), list): return None
        total += len(scope["spans"])
    return total


class Capture:
    def __init__(self, output, state, store, telemetry, retained_bytes=None,
                 docker_log_timeout_seconds=None, docker_window_seconds=None):
        self.output, self.state_dir, self.store, self.telemetry = Path(output), Path(state), store, telemetry
        self.retained_bytes = RETAINED_BYTES if retained_bytes is None else retained_bytes
        if type(self.retained_bytes) is not int or not 1 <= self.retained_bytes <= 8 * 1024 ** 3:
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

    def _docker_window(self, module, container, since, now):
        """Read one complete, earliest bounded interval, never a tail prefix.

        The returned end is the only candidate cursor. Smaller intervals are
        persisted as retry configuration, not as an acknowledgement of input.
        """
        if since > now:
            raise RuntimeError('DOCKER_CURSOR_IN_FUTURE')
        record = self._module(module)
        seconds = record.get('dockerWindowSeconds', self.docker_window_seconds)
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= MAX_DOCKER_WINDOW_SECONDS:
            raise RuntimeError('CAPTURE_WINDOW_INVALID')
        if seconds > self.docker_window_seconds:
            seconds = self.docker_window_seconds
            record['dockerWindowSeconds'] = seconds
            self._persist()
        until = min(now, since + datetime.timedelta(seconds=seconds))
        deadline = time.monotonic() + max(DOCKER_WINDOW_TIMEOUT_SECONDS, self.docker_log_timeout_seconds + 5)
        for attempt in range(1, DOCKER_WINDOW_ATTEMPTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('DOCKER_WINDOW_TIME_LIMIT')
            try:
                raw = self._docker_logs(container, _stamp(since), _stamp(until),
                                        timeout=min(self.docker_log_timeout_seconds, remaining))
            except RuntimeError as error:
                if str(error) != 'DOCKER_LOG_OUTPUT_LIMIT':
                    raise
                smaller = since + (until - since) / 2
                if smaller <= since:
                    raise RuntimeError('DOCKER_TIMESTAMP_DENSITY_LIMIT') from None
                until = smaller
                record['dockerWindowSeconds'] = (until - since).total_seconds()
                self._persist()
                continue
            record['dockerRead'] = {'from': _stamp(since), 'until': _stamp(until), 'bytes': len(raw),
                                    'attempts': attempt, 'lagSeconds': max(0, (now - until).total_seconds()),
                                    'readTimeoutSeconds': self.docker_log_timeout_seconds,
                                    'maximumWindowSeconds': self.docker_window_seconds,
                                    'windowSeconds': (until - since).total_seconds()}
            if self.grow_empty_windows and not raw and until < now:
                record['dockerWindowSeconds'] = min(self.docker_window_seconds, (until - since).total_seconds() * 2)
            self._persist()
            return _stamp(until), raw
        raise RuntimeError('DOCKER_WINDOW_RETRY_LIMIT')

    def _segments(self, module):
        record = self._module(module); legacy = self.output / (module + "-resource-spans.jsonl")
        if legacy.exists() and not any(item["path"] == legacy.name for item in record["segments"]):
            record["segments"].append({"path": legacy.name, "kind": "legacy", "confirmed": False}); self._persist()
        return record["segments"]

    def _segment(self, module, path): return next(item for item in self._segments(module) if item["path"] == path.name)

    def _recover_interrupted_appends(self, module):
        """Recover a raw append that reached disk before its state checkpoint."""
        record = self._module(module)
        for segment in self._segments(module):
            if not segment.get("appendPending"):
                continue
            path = self.output / segment["path"]
            if path.exists():
                with path.open("rb") as stream:
                    for raw in stream:
                        record["recentDigests"].append(hashlib.sha256(raw.rstrip(b"\n")).hexdigest())
            segment["appendPending"] = False
        record["recentDigests"] = record["recentDigests"][-MAX_DIGESTS:]
        self._persist()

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
            return {"offset": 0, "observedSize": 0, "sameSource": True}
        stat = path.stat()
        return {"offset": int(row[2]), "observedSize": int(row[3]),
                "sameSource": (str(stat.st_dev), str(stat.st_ino)) == (str(row[0]), str(row[1]))}

    def _drain(self, module, page, ref):
        for segment in self._segments(module):
            path = self.output / segment["path"]
            if not path.exists(): continue
            stat = path.stat()
            stamp = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
            if segment.get('confirmed') and segment.get('acknowledgedStat') == stamp:
                # The database has one current cursor per stream. Reopening
                # an acknowledged archive after switching would replay it.
                continue
            position = self._source_position(page, path, ref)
            if position and position.get("sameSource", True) and position.get("offset") == path.stat().st_size:
                segment.update(confirmed=True, acknowledged=True, pendingSpans=0, acknowledgedStat=stamp)
                self._persist()
                continue
            batch = self.store.ingest(page["tenant"], page["sourceId"], path, ref,
                                      self.telemetry[module]["sha256"], max_batch_spans=MESSAGE_SPANS)
            segment["lastIngest"] = batch
            source = batch.get("source", {})
            unsafe = {"RECORD_SPAN_LIMIT", "RECORD_BYTE_LIMIT", "LINE_BYTE_LIMIT", "PARTIAL_LINE_BYTE_LIMIT"}
            if batch.get("status") == "REJECTED": raise RuntimeError("INGEST_REJECTED")
            if unsafe.intersection(batch.get("reasons", [])):
                raise RuntimeError("SEGMENT_NOT_CONFIRMED")
            if source.get("offset") != source.get("observedSize"):
                pending = sorted({'BATCH_SPAN_LIMIT', 'BATCH_BYTE_LIMIT'}.intersection(batch.get('reasons', [])))
                no_progress = (position or {}).get('sameSource', True) and source.get('offset', 0) <= (position or {}).get('offset', 0)
                if not pending or no_progress:
                    raise RuntimeError("SEGMENT_NOT_CONFIRMED")
                segment.update(confirmed=False, acknowledged=False, pendingSpans=None,
                               backlog={"offset": source.get("offset"), "observedSize": source.get("observedSize"),
                                        "remainingBytes": source.get("observedSize", 0) - source.get("offset", 0),
                                        "reason": pending[0]})
                self._module(module)['pollPartialReasons'] = pending
                self._persist()
                return False
            if batch.get("status") == "PARTIAL" or batch.get("reasons"):
                record = self._module(module)
                record["pollPartialReasons"] = sorted(set(record.get("pollPartialReasons", []) + batch.get("reasons", [])))[:MAX_HISTORY]
                record['coverageReasons'] = sorted(set(record.get('coverageReasons', []) + batch.get('reasons', [])))[:MAX_HISTORY]
            segment.pop('backlog', None)
            segment.update(confirmed=True, acknowledged=True, pendingSpans=0, acknowledgedStat=stamp); self._persist()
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

    def _append(self, module, page, ref, payload, count):
        active = self._active(module, create=False)
        if active is not None and active.exists() and self._segment(module, active).get("pendingSpans", 0) + count > MESSAGE_SPANS:
            # Drain a <=800-span batch, then continue using this same raw file.
            if not self._drain(module, page, ref):
                return False
        if active is not None and active.exists() and active.stat().st_size + len(payload) + 1 > ACTIVE_BYTES:
            if not self._drain(module, page, ref):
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
        # If power fails after fsync, this durable marker makes restart rebuild
        # deduplication state before it reads the Docker lookback again.
        segment["appendPending"] = True
        self._persist()
        with active.open("ab") as stream:
            stream.write(payload + b"\n"); stream.flush(); os.fsync(stream.fileno())
        self._record_retention(module, next_bytes)
        segment.update(pendingSpans=segment.get("pendingSpans", 0) + count, acknowledged=False, confirmed=False, appendPending=False)
        self._persist()
        return True

    def poll_module(self, module, page):
        record = self._module(module); self._check_binding(module, page); self._reader_provenance(module); self._recover_interrupted_appends(module)
        record.pop("retention", None)
        try:
            self._record_retention(module, self._retained_bytes(module))
        except OSError:
            # A failed quota observation must not invent available space.
            pass
        record["pollPartialReasons"] = []
        self._status(module, lastStatus="RUNNING", lastReason=None)
        ref = SnapshotRef(page["tenant"], page["ref"]["runId"], page["ref"]["indexSha256"])
        if not self._drain(module, page, ref):
            pending = record.get('pollPartialReasons') or ['BATCH_SPAN_LIMIT']
            record.update(lastStatus="PARTIAL", lastReason=pending[0],
                          partialReasons=sorted(set(record.get("coverageReasons", []) + pending)))
            self._status(module, **record)
            return {"captureStatus": record["lastStatus"], "newResourceMessages": 0, "spans": 0,
                    "malformedOrBudgeted": 0, "dockerCursor": record.get("dockerCursor"),
                    "history": record["history"], "backlog": True}
        container, now, prior = self._container(module), _now(), record.get("dockerCursor")
        if record.get("container") != container:
            since_at = now - datetime.timedelta(seconds=LOOKBACK_SECONDS)
            record["history"] = (record["history"] + [{"status": "UNVERIFIED", "reason": "CONTAINER_RESTART_OR_BOOTSTRAP", "from": prior, "to": _stamp(since_at)}])[-MAX_HISTORY:]
        else: since_at = datetime.datetime.fromisoformat(prior) if prior else now - datetime.timedelta(seconds=LOOKBACK_SECONDS)
        until, raw = self._docker_window(module, container, since_at, now)
        recent, written, spans, malformed, pending_raw = set(record.get("recentDigests", [])), 0, 0, 0, False
        for line in raw.splitlines():
            start = line.find(b"{")
            if start < 0: continue
            payload = line[start:]
            if len(payload) > MESSAGE_BYTES: malformed += 1; continue
            try: item = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, ValueError): malformed += 1; continue
            count = _span_count(item) if isinstance(item, dict) and "resource" in item else None
            if count is None or count > MESSAGE_SPANS: malformed += 1; continue
            digest = hashlib.sha256(payload).hexdigest()
            if digest in recent: continue
            if not self._append(module, page, ref, payload, count):
                pending_raw = True
                break
            recent.add(digest); written += 1; spans += count
        record["recentDigests"] = list(recent)[-MAX_DIGESTS:]; self._persist()
        if not self._drain(module, page, ref) or pending_raw:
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
            if expected is None:
                return self._watch(pages, once, interval)
            state = self.state_dir.resolve()
            compose = (state / "compose.json").read_bytes()
            with os.fdopen(int(os.environ.pop(CAPTURE_WORK_FD)), "wb") as work:
                os.set_inheritable(work.fileno(), False)
                work_fds = (work.fileno(),)
                _, project, docker_host = _checked_configuration(
                    state, pages, self.telemetry, compose, expected, pass_fds=work_fds,
                )
                self.state_dir = state
                self._compose = compose
                self._compose_project = project
                self._docker_host = docker_host
                self._work_fds = work_fds
                try:
                    return self._watch(pages, once, interval)
                finally:
                    self._compose = None
                    self._compose_project = None
                    self._docker_host = None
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
