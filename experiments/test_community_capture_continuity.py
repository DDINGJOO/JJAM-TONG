"""Replay the collector CLI, supervisor CLI and public status route offline.

From the repository root run:
    python3 -B -m unittest -v experiments.test_community_capture_continuity
Docker and store doubles run in temporary directories. HTTP goes through the
public handler over a Unix socket pair. The public archive API refuses pending
segments and verifies recovered copies after a crash following the store commit.
The replay also replaces a committed prefix or tail in place, preserves the file
identity and size, and tries both the original and replacement SHA-256 values.
The committed-status tests run real TraceIngest with a temporary cursor store:
    python3 -B -m unittest -v experiments.test_community_capture_continuity -k committed_ingest
"""

from contextlib import contextmanager
import datetime
import hashlib
from http.client import HTTPResponse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import ModuleType, SimpleNamespace
import unittest

from experiments import community_capture
from experiments.community_capture_archive_lab import ArchiveError, archive_segment
from experiments.test_community_capture import Store
from jjamtong.tools.evidence_web.server import Handler
from jjamtong.tools.method_evidence.evidence import RESOURCE_KEYS
from jjamtong.tools.service_analysis.__main__ import QUERY_CONTRACT, SERVICE_ROUTES
from jjamtong.tools.service_analysis.collection_status import CollectionStatusWorkspace


ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR = "experiments.community_capture_supervisor"
COLLECTOR = "experiments.community_msa"
EXIT_AT_CHECKPOINT = 73
DOCKER_STUB = """\
#!/bin/sh
case "$*" in
    'context inspect --format {{json .Endpoints.docker.Host}}') printf '"%s"\\n' "$DOCKER_HOST" ;;
    *' info --format {{json .ID}}') /bin/cat "$CAPTURE_FIXTURE/engine.json" ;;
    *' config --format json -- '*) /bin/cat ;;
    *' ps -q -- '*)
        if [ "$TRACE_INGEST_STORE" = 1 ]; then
            for module do :; done
            printf '%s\\n' "$module"
        else
            printf '%s\\n' "${CAPTURE_CONTAINER:-synthetic-container}"
        fi ;;
    *' logs --since '*)
        : > "$CAPTURE_FIXTURE/log-read-started"
        while [ ! -f "$CAPTURE_FIXTURE/release-log-read" ]; do /bin/sleep 0.02; done
        /bin/cat "$CAPTURE_FIXTURE/payload.jsonl" ;;
    *) exit 4 ;;
esac
"""


def read_json(path):
    return json.loads(path.read_bytes())


def record(number, spans=1):
    return json.dumps({"resource": {"number": number}, "scopeSpans": [{"spans": [{}] * spans}]}).encode() + b"\n"


TRACE_BUILD = {"repository": "local:synthetic", "revision": "rev-a", "build": "build-a",
               "module": "synthetic", "artifactSha256": "a" * 64}


def valid_trace_record():
    values = dict(TRACE_BUILD, configSha256="b" * 64)
    attributes = [{"key": RESOURCE_KEYS[key], "value": {"stringValue": value}}
                  for key, value in values.items()]
    span = {"traceId": "1" * 32, "spanId": "2" * 16}
    return json.dumps({"resource": {"attributes": attributes}, "scopeSpans": [{"spans": [span]}]}).encode() + b"\n"


def install_trace_store(fixture, event, interrupt):
    # Provide the driver's JSON wrapper for import only. All database access
    # below uses a temporary transaction double with no socket or DSN lookup.
    driver = ModuleType("psycopg")
    types = ModuleType("psycopg.types")
    json_types = ModuleType("psycopg.types.json")
    json_types.Jsonb = lambda value: SimpleNamespace(obj=value)
    sys.modules.update({module.__name__: module for module in (driver, types, json_types)})
    from jjamtong.collectors.trace_ingest.ingest import TraceIngest

    path = fixture / "trace-cursors.json"

    class Transaction:
        def __init__(self):
            self.rows = {tuple(key): value for key, value in read_json(path)} if path.exists() else {}
            self.committed_key = None
            self.batch_counts = None

        def execute(self, query, params):
            if query.startswith("SELECT device_id,inode_id,byte_offset,observed_size,recovery_reasons "):
                row = self.rows.get(params)
                return SimpleNamespace(fetchone=lambda: row)
            if query.startswith("INSERT INTO jjamtong_trace_v1.ingest_batch "):
                return SimpleNamespace(fetchone=lambda: (1,))
            if query.startswith("SELECT fingerprint FROM jjamtong_trace_v1.observation "):
                return SimpleNamespace(fetchone=lambda: None)
            if query.startswith(("INSERT INTO jjamtong_trace_v1.observation ",
                                 "INSERT INTO jjamtong_trace_v1.outcome ")):
                return None
            if query.startswith("UPDATE jjamtong_trace_v1.ingest_batch "):
                self.batch_counts = dict(accepted=params[0], rejected=params[1])
                return None
            if query.startswith("INSERT INTO jjamtong_trace_v1.source_cursor "):
                tenant, source, run, index, device, inode, offset, size, reasons = params
                self.committed_key = (tenant, source, run, index)
                self.rows[self.committed_key] = [device, inode, offset, size, reasons.obj]
                return None
            raise AssertionError(query)

    @contextmanager
    def connect(store):
        assert store.dsn == "synthetic-offline"
        transaction = Transaction()
        yield transaction
        key = transaction.committed_key
        if key is not None:
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(list(transaction.rows.items())))
            temporary.replace(path)
            event("trace-commit", key=key, cursor=transaction.rows[key], **transaction.batch_counts)
            interrupt("store-commit")

    TraceIngest.initialize = lambda store: None
    TraceIngest._connect = connect
    TraceIngest._selected_index = lambda store, ref: {"buildIdentity": TRACE_BUILD, "methods": []}


def install_fixture(fixture):
    """Install only in the disposable children via their temporary sitecustomize."""
    cursors = fixture / "store-cursors.json"
    capture_state = fixture / "capture output" / "capture-state.json"

    def event(kind, **details):
        with (fixture / "events.jsonl").open("a") as events:
            print(json.dumps(dict(details, kind=kind, pid=os.getpid())), file=events)

    def replace_record(path, number):
        original, replacement = record(number), record(99)
        assert len(original) == len(replacement)
        with path.open("r+b") as stream:
            stream.seek(stream.read().index(original))
            stream.write(replacement)

    class PersistentStore(Store):
        def __init__(self, dsn):
            assert dsn == "synthetic-offline"
            super().__init__()
            if cursors.exists():
                self.cursors = {tuple(key): tuple(value) for key, value in read_json(cursors)}

        def initialize(self):
            pass

        @staticmethod
        def _complete_lines(path, offset):
            if str(offset) in os.environ.get("EXPECT_FROZEN_OFFSET", "").split(","):
                assert not isinstance(path, Path), "Replay passed the mutable path to the line reader"
            with path.open("rb") as stream:
                stream.seek(offset)
                lines = stream.readlines()
            target = os.environ.get("MUTATE_DURING_READER")
            if target is not None and record(int(target)) in lines:
                raw = next((fixture / "capture output").glob("*.jsonl"))
                replace_record(raw, int(target))
            size = sum(map(len, lines))
            return lines, offset + size, size, []

        def ingest(self, tenant, source, path, ref, config, max_batch_spans):
            if "STORE_BATCH_SPANS" in os.environ:
                max_batch_spans = min(max_batch_spans, int(os.environ["STORE_BATCH_SPANS"]))
            position = self.source_position(tenant, source, path, ref)
            start = position["offset"] if position["sameSource"] else 0
            stat = path.stat()
            if os.environ.get("REQUIRE_PRECOMMIT_PROOF") == "1":
                segments = (segment for module in read_json(capture_state)["modules"].values()
                            for segment in module["segments"] if segment["path"] == path.name)
                segment, = segments
                proof = segment["ingestProof"]
                assert proof["stat"][:3] == [stat.st_dev, stat.st_ino, stat.st_size]
                assert proof["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
            lines, _, _, _ = self._complete_lines(path, start)
            target = os.environ.get("MUTATE_DURING_INGEST")
            if target is not None and record(int(target)) in lines:
                replace_record(path, int(target))
            offset, spans, records = start, 0, []
            for raw in lines:
                value = json.loads(raw)
                count = sum(len(scope["spans"]) for scope in value["scopeSpans"])
                assert count <= max_batch_spans
                if spans + count > max_batch_spans:
                    break
                offset += len(raw)
                spans += count
                records.append(value["resource"]["number"])
            self.cursors[(tenant, source, ref.run_id, ref.index_sha256)] = (
                stat.st_dev, stat.st_ino, offset, stat.st_size)
            temporary = cursors.with_suffix(".tmp")
            temporary.write_text(json.dumps(list(self.cursors.items())))
            temporary.replace(cursors)
            event("ingest", path=path.name, start=start, offset=offset, records=records)
            pending = offset < stat.st_size
            if not pending:
                interrupt("store-commit")
            return {"status": "PARTIAL" if pending else "INGESTED", "source": {"offset": offset,
                    "observedSize": stat.st_size}, "reasons": ["BATCH_SPAN_LIMIT"] if pending else []}

    def logs(_capture, container, since, until, timeout=None):
        event("read", container=container, since=since, until=until)
        replacement = fixture / "replace-engine-during-read.json"
        if replacement.exists():
            replacement.replace(fixture / "engine.json")
        if os.environ.get("TRACE_INGEST_STORE") == "1":
            return (fixture / f"{container}.jsonl").read_bytes()
        return (fixture / "payload.jsonl").read_bytes()

    Capture = community_capture.Capture
    append = Capture._append
    record_retention = Capture._record_retention
    persist = Capture._persist
    written = 0

    def interrupt(boundary):
        armed = fixture / "interrupt-at"
        if armed.exists() and armed.read_text() == boundary:
            armed.unlink()
            (fixture / "interrupted.json").write_bytes(capture_state.read_bytes())
            os._exit(EXIT_AT_CHECKPOINT)

    if os.environ.get("TRACE_INGEST_STORE") == "1":
        install_trace_store(fixture, event, interrupt)
        community_capture._now = lambda: datetime.datetime.fromisoformat((fixture / "clock").read_text())
    else:
        adapter = ModuleType("jjamtong.collectors.trace_ingest.ingest")
        adapter.TraceIngest = PersistentStore
        sys.modules[adapter.__name__] = adapter

    def append_with_interruption(capture, module, page, ref, payload, count, digest, snapshots):
        nonlocal written
        result = append(capture, module, page, ref, payload, count, digest, snapshots)
        if result:
            written += 1
            if written == int(os.environ.get("INTERRUPT_RECORD", "1")):
                interrupt("append-checkpoint")
            target = os.environ.get("MUTATE_AFTER_APPEND")
            if target is not None and payload + b"\n" == record(int(target)):
                replace_record(capture._active(module), int(target))
        return result

    def retention_with_interruption(capture, module, used_bytes):
        record_retention(capture, module, used_bytes)
        segments = capture._module(module)["segments"]
        if segments and segments[-1].get("appendPending"):
            interrupt("raw-fsync")

    def persist_with_interruption(capture):
        persist(capture)
        armed = fixture / "interrupt-at"
        if not armed.exists() or armed.read_text() != "torn-write":
            return
        for module in capture.data["modules"].values():
            for segment in module["segments"]:
                if segment.get("appendPending"):
                    with (capture.output / segment["path"]).open("ab") as stream:
                        stream.write((fixture / "payload.jsonl").read_bytes()[:7])
                        stream.flush()
                        os.fsync(stream.fileno())
                    interrupt("torn-write")

    if "WAIT_IN_DOCKER" not in os.environ:
        Capture._docker_logs = logs
    Capture._append = append_with_interruption
    Capture._record_retention = retention_with_interruption
    Capture._persist = persist_with_interruption
    if "ACTIVE_BYTES" in os.environ:
        community_capture.ACTIVE_BYTES = int(os.environ["ACTIVE_BYTES"])


class CommunityCaptureContinuityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="capture-continuity-")
        self.addCleanup(temporary.cleanup)
        self.fixture = Path(temporary.name).resolve()
        bin_dir = self.fixture / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(DOCKER_STUB)
        docker.chmod(0o700)
        (self.fixture / "sitecustomize.py").write_text(
            "import os\nfrom pathlib import Path\n"
            "from experiments.test_community_capture_continuity import install_fixture\n"
            "install_fixture(Path(os.environ['CAPTURE_FIXTURE']))\n"
        )
        self.env = {"PATH": str(bin_dir), "PYTHONPATH": os.pathsep.join((str(self.fixture), str(ROOT))),
                    "PYTHONDONTWRITEBYTECODE": "1", "CAPTURE_FIXTURE": str(self.fixture),
                    "DOCKER_CONFIG": str(self.fixture / "docker-config"),
                    "DOCKER_HOST": "unix://" + str(self.fixture / "unused.sock"),
                    "JJAMTONG_EVIDENCE_DSN": "synthetic-offline"}
        self.output = self.fixture / "capture output"
        self.output.mkdir()
        self.capture_state = self.output / "capture-state.json"
        self.supervisor_state = self.output / "capture-supervisor.json"
        self.payload = self.fixture / "payload.jsonl"
        self.engine = self.fixture / "engine.json"
        self.engine.write_text(json.dumps("synthetic-engine"))

    def supervise(self, max_restarts):
        command = [sys.executable, "-B", "-m", SUPERVISOR, "--output", str(self.output),
                   "--max-restarts", str(max_restarts)]
        process = subprocess.Popen(command, cwd=ROOT, env=self.env, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.cleanup_process, process)
        return process

    def poll(self, *options):
        return subprocess.run(self.poll_command(*options), cwd=ROOT, env=self.env,
                              capture_output=True, text=True, timeout=10)

    def poll_command(self, *options):
        return [sys.executable, "-B", "-m", COLLECTOR, "poll", "--output", str(self.output), *options]

    def http_status(self, now=None):
        route = "/api/service/collection-status"
        workspace = CollectionStatusWorkspace(object(), self.capture_state, now=now)
        server = SimpleNamespace(workspace=workspace, scheme="http", authorities={"localhost"}, accounts=None,
                                 history_hook=None, query_contract=QUERY_CONTRACT, assets={},
                                 routes=SERVICE_ROUTES, query_for=None)
        client, peer = socket.socketpair()
        with client, peer:
            client.settimeout(5)
            client.sendall(f"GET {route} HTTP/1.0\r\nHost: localhost\r\n\r\n".encode())
            Handler(peer, ("localhost", 0), server)
            with HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(200, response.status)
                self.assertEqual(QUERY_CONTRACT, response.getheader("X-JJAM-TONG-Query-Contract"))
                return json.load(response)

    @staticmethod
    def cleanup_process(process):
        if process.poll() is None:
            process.terminate()
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)

    def stop(self, process):
        process.terminate()
        _, errors = process.communicate(timeout=10)
        self.assertEqual(0, process.returncode, errors)
        state = read_json(self.supervisor_state)
        self.assertEqual(("STOPPED", "STOP_REQUESTED", process.pid),
                         (state["status"], state["reason"], state["supervisorPid"]))

    def wait_for(self, process, path, predicate):
        deadline = time.monotonic() + 20
        latest = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                _, errors = process.communicate()
                self.fail(f"Supervisor exited with {process.returncode}: {errors}")
            try:
                latest = read_json(path)
            except FileNotFoundError:
                pass
            else:
                if predicate(latest):
                    return latest
            time.sleep(0.02)
        self.fail(f"Timed out waiting for {path.name}: {latest!r}")

    def configure(self, module, *other_modules):
        modules = (module, *other_modules)
        state = self.fixture / "separate project" / module
        state.mkdir(parents=True)
        (state / "compose.json").write_text(json.dumps({"name": "continuity", "services": dict.fromkeys(modules, {})}))
        (state / "telemetry.json").write_text(json.dumps(dict.fromkeys(modules, {"sha256": "b" * 64})))
        pages = {name: {"tenant": "synthetic", "sourceId": f"stream-{name}",
                        "ref": {"runId": f"run-{name}", "indexSha256": "a" * 64}} for name in modules}
        (self.output / "integration.json").write_text(json.dumps({"state": str(state), "pages": pages}))

    def replay(self, module, boundary, *, segment_bytes=None, interrupt_record=1):
        self.configure(module)
        self.payload.write_bytes(b"")
        bound = self.poll()
        self.assertEqual(0, bound.returncode, bound.stderr)
        bootstrap = read_json(self.capture_state)["modules"][module]["dockerCursor"]
        legacy = self.output / f"{module}-resource-spans.jsonl"
        legacy.write_bytes(record(0))
        self.payload.write_bytes(record(1) + b"{malformed\n")
        if segment_bytes is not None:
            self.env["ACTIVE_BYTES"] = str(segment_bytes)

        original = self.supervise(max_restarts=0)
        self.wait_for(original, self.capture_state,
                      lambda data: data["modules"][module]["dockerCursor"] != bootstrap)
        self.stop(original)
        before = read_json(self.capture_state)["modules"][module]
        cursor = before["dockerCursor"]
        self.assertEqual("MALFORMED_OR_BUDGETED_INPUT", before["history"][-1]["reason"])
        self.assertEqual("UNVERIFIED", before["historicalIntegrity"]["status"])

        (self.fixture / "interrupt-at").write_text(boundary)
        tail = [record(number) for number in range(2, interrupt_record + 3)]
        self.env["INTERRUPT_RECORD"] = str(interrupt_record)
        self.payload.write_bytes(record(1) + b"".join(tail))
        restarted = self.supervise(max_restarts=1)
        retry = self.wait_for(restarted, self.supervisor_state, lambda item: (
            item["supervisorPid"] == restarted.pid and item["status"] == "RUNNING" and item["attempt"] == 2))
        self.assertEqual((EXIT_AT_CHECKPOINT, "CHILD_EXITED"), (retry["lastExitCode"], retry["lastFailure"]))
        self.wait_for(restarted, self.capture_state,
                      lambda data: data["modules"][module]["dockerCursor"] != cursor)
        self.stop(restarted)

        interrupted = read_json(self.fixture / "interrupted.json")["modules"][module]
        self.assertEqual(cursor, interrupted["dockerCursor"])
        pending = interrupted["segments"][-1]
        self.assertEqual(boundary == "raw-fsync", pending["appendPending"])
        recovered = read_json(self.capture_state)["modules"][module]
        self.assertGreater(recovered["dockerCursor"], cursor)
        self.assertEqual(before["binding"], recovered["binding"])
        self.assertEqual(before["history"], recovered["history"])
        self.assertEqual(before["historicalIntegrity"], recovered["historicalIntegrity"])
        self.assertEqual(before["reader"], recovered["reader"])
        self.assertTrue(all(segment["confirmed"] and segment["pendingSpans"] == 0
                            and not segment.get("appendPending") for segment in recovered["segments"]))

        events = [json.loads(line) for line in (self.fixture / "events.jsonl").read_text().splitlines()]
        resumed = [item for item in events if item["pid"] == retry["childPid"]]
        self.assertEqual(("read", cursor, interrupted["dockerRead"]["until"]),
                         (resumed[0]["kind"], resumed[0]["since"], resumed[0]["until"]))
        self.assertEqual(("ingest", pending["path"]), (resumed[1]["kind"], resumed[1]["path"]))
        actual_line_count = len(record(1)) + sum(len(line) for line in tail[:interrupt_record])
        segments = sorted(self.output.glob(f"{module}-resource-spans-*.jsonl"))
        previous_bytes = sum(path.stat().st_size for path in segments if path.name < pending["path"])
        self.assertEqual(actual_line_count - previous_bytes, resumed[1]["offset"])
        self.assertEqual(segment_bytes is not None, len(segments) > 1)
        self.assertEqual([record(1), *tail], [line for path in segments for line in path.read_bytes().splitlines(True)])
        self.assertEqual(record(0), legacy.read_bytes())

        status = self.http_status()["modules"][0]
        self.assertEqual(("RECENT", "PARTIAL", recovered["dockerCursor"]),
                         (status["health"], status["coverage"], status["lastConfirmedDockerUntil"]))
        self.assertIn("HISTORICAL_COVERAGE_UNVERIFIED", status["reasons"])
        self.assertIn("HISTORICAL_INPUT_INTEGRITY_UNVERIFIED", status["reasons"])

    def test_restart_verifies_then_drains_fsynced_record_in_rotated_segment(self):
        self.replay("inventory-projector", "raw-fsync", segment_bytes=len(record(1)))

    def test_restart_deduplicates_append_checkpoint_in_existing_segment(self):
        self.replay("billing-exporter", "append-checkpoint")

    def test_restart_replays_more_than_the_recent_digest_limit(self):
        self.replay("shipment-timeline", "append-checkpoint", segment_bytes=45_000, interrupt_record=1025)

    def assert_trace_status(self, module, phase, reasons):
        checkpoint = read_json(self.capture_state)["modules"][module]
        now = datetime.datetime.fromisoformat((self.fixture / "clock").read_text())
        status = next(item for item in self.http_status(now=lambda: now)["modules"] if item["module"] == module)
        self.assertEqual(phase, checkpoint["lastStatus"])
        self.assertEqual(reasons, checkpoint["partialReasons"])
        self.assertEqual(reasons, checkpoint.get("coverageReasons", []))
        self.assertEqual((phase, checkpoint["dockerCursor"]),
                         (status["lastStatus"], status["lastConfirmedDockerUntil"]))
        self.assertEqual(phase == "PARTIAL", "COLLECTION_INPUT_PARTIAL" in status["reasons"])
        return checkpoint

    def trace_commits(self):
        return [entry for line in (self.fixture / "events.jsonl").read_text().splitlines()
                if (entry := json.loads(line))["kind"] == "trace-commit"]

    def tick_trace_clock(self):
        clock = self.fixture / "clock"
        now = (datetime.datetime.fromisoformat(clock.read_text()) + datetime.timedelta(seconds=1)
               if clock.exists() else datetime.datetime.now(datetime.timezone.utc))
        clock.write_text(now.isoformat())

    def crash_after_trace_commit(self, module, payload, expected_raw, reasons, *, accepted):
        before = read_json(self.capture_state)["modules"][module]
        self.tick_trace_clock()
        (self.fixture / f"{module}.jsonl").write_bytes(payload)
        (self.fixture / "interrupt-at").write_text("store-commit")
        crashed = self.poll()
        self.assertEqual(EXIT_AT_CHECKPOINT, crashed.returncode, crashed.stderr)
        interrupted = read_json(self.fixture / "interrupted.json")["modules"][module]
        self.assertEqual(before["dockerCursor"], interrupted["dockerCursor"])
        self.assertEqual(before.get("coverageReasons"), interrupted.get("coverageReasons"))
        segment, = interrupted["segments"]
        self.assertFalse(segment["confirmed"])
        raw_path = self.output / segment["path"]
        self.assertEqual(expected_raw, raw_path.read_bytes())
        self.assertEqual(hashlib.sha256(expected_raw).hexdigest(), segment["ingestProof"]["sha256"])
        commit = self.trace_commits()[-1]
        self.assertEqual(["synthetic", f"stream-{module}", f"run-{module}", "a" * 64], commit["key"])
        self.assertEqual([len(expected_raw), len(expected_raw), reasons], commit["cursor"][2:])
        self.assertEqual((accepted, 1 - accepted), (commit["accepted"], commit["rejected"]))
        return interrupted, raw_path

    def test_committed_ingest_partial_survives_restart_and_quiet_poll(self):
        module, other = "parcel-ledger", "inventory-snapshot"
        self.configure(module, other)
        self.env["TRACE_INGEST_STORE"] = "1"
        self.tick_trace_clock()
        payload_file = self.fixture / f"{module}.jsonl"
        other_payload = self.fixture / f"{other}.jsonl"
        payload_file.write_bytes(b"")
        other_payload.write_bytes(valid_trace_record())
        started = self.poll()
        self.assertEqual(0, started.returncode, started.stderr)
        self.assert_trace_status(module, "CURRENT", [])
        self.assert_trace_status(other, "CURRENT", [])

        invalid = b'{"resource":false,"scopeSpans":[]}\n'
        cursor_file = self.fixture / "trace-cursors.json"
        bad_span = record(1)  # Docker framing accepts the line. TraceIngest rejects the missing span IDs.
        for payload, raw, reasons in (
                (invalid, invalid, ["INVALID_RESOURCE"]),
                (bad_span, invalid + bad_span, ["INVALID_RESOURCE", "INVALID_SPAN_ID"])):
            with self.subTest(reasons=reasons):
                interrupted, raw_path = self.crash_after_trace_commit(module, payload, raw, reasons, accepted=0)
                committed = cursor_file.read_bytes()
                commits = self.trace_commits()

                resumed = self.poll()
                self.assertEqual(0, resumed.returncode, resumed.stderr)
                recovered = self.assert_trace_status(module, "PARTIAL", reasons)
                self.assertGreater(recovered["dockerCursor"], interrupted["dockerCursor"])
                self.assertEqual(interrupted["history"], recovered["history"])
                self.assertTrue(recovered["segments"][0]["confirmed"])
                self.assertNotIn("dockerReplay", recovered)
                self.assert_trace_status(other, "CURRENT", [])

                payload_file.write_bytes(b"")
                other_payload.write_bytes(b"")
                self.tick_trace_clock()
                quiet = self.poll()
                self.assertEqual(0, quiet.returncode, quiet.stderr)
                self.assert_trace_status(module, "PARTIAL", reasons)
                self.assert_trace_status(other, "CURRENT", [])
                self.assertEqual(raw, raw_path.read_bytes())
                self.assertEqual(committed, cursor_file.read_bytes())
                self.assertEqual(commits, self.trace_commits())

    def test_committed_ingest_valid_survives_restart_and_requires_known_reasons(self):
        module = "audit-publisher"
        self.configure(module)
        self.env["TRACE_INGEST_STORE"] = "1"
        self.tick_trace_clock()
        payload_file = self.fixture / f"{module}.jsonl"
        payload_file.write_bytes(b"")
        started = self.poll()
        self.assertEqual(0, started.returncode, started.stderr)
        payload = valid_trace_record()
        interrupted, raw_path = self.crash_after_trace_commit(module, payload, payload, [], accepted=1)
        cursor_file = self.fixture / "trace-cursors.json"
        committed = cursor_file.read_bytes()
        commits = self.trace_commits()

        unreadable = json.loads(committed)
        unreadable[0][1][4] = None
        cursor_file.write_text(json.dumps(unreadable))
        failed = self.poll()
        self.assertEqual(1, failed.returncode, failed.stderr)
        self.assertIn("SEGMENT_NOT_CONFIRMED", failed.stderr)
        status, = self.http_status()["modules"]
        self.assertEqual(("FAILED", interrupted["dockerCursor"]),
                         (status["lastStatus"], status["lastConfirmedDockerUntil"]))
        self.assertFalse(read_json(self.capture_state)["modules"][module]["segments"][0]["confirmed"])
        self.assertEqual(commits, self.trace_commits())

        cursor_file.write_bytes(committed)
        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        recovered = self.assert_trace_status(module, "CURRENT", [])
        self.assertGreater(recovered["dockerCursor"], interrupted["dockerCursor"])
        self.assertTrue(recovered["segments"][0]["confirmed"])
        self.assertNotIn("dockerReplay", recovered)
        payload_file.write_bytes(b"")
        self.tick_trace_clock()
        quiet = self.poll()
        self.assertEqual(0, quiet.returncode, quiet.stderr)
        self.assert_trace_status(module, "CURRENT", [])
        self.assertEqual(payload, raw_path.read_bytes())
        self.assertEqual(committed, cursor_file.read_bytes())
        self.assertEqual(commits, self.trace_commits())

    def check_archive_after_store_commit(self, module, *, legacy, edit=None, remove_proof=False):
        self.configure(module)
        self.payload.write_bytes(b"{malformed\n")
        initial = self.poll()
        self.assertEqual(0, initial.returncode, initial.stderr)
        prefix = record(41, spans=800) if legacy else record(41) + record(42)
        tail = record(43)
        raw = prefix + tail
        if legacy:
            (self.output / f"{module}-resource-spans.jsonl").write_bytes(raw)
            self.payload.write_bytes(b"")
        else:
            # End the first Docker window with part of the prefix already
            # committed. The next window's replay cannot prove those bytes.
            self.payload.write_bytes(record(41))
            started = self.poll()
            self.assertEqual(0, started.returncode, started.stderr)
            self.env["STORE_BATCH_SPANS"] = "1"
            self.payload.write_bytes(record(42) + tail)

        before = read_json(self.capture_state)["modules"][module]
        self.env["REQUIRE_PRECOMMIT_PROOF"] = "1"
        first_batch = self.poll()
        self.assertEqual(0, first_batch.returncode, first_batch.stderr)
        partial = read_json(self.capture_state)["modules"][module]
        segment, = partial["segments"]
        path = self.output / segment["path"]
        self.assertEqual(raw, path.read_bytes())
        self.assertEqual((False, len(prefix), len(tail)),
                         (segment["confirmed"], segment["backlog"]["offset"], segment["backlog"]["remainingBytes"]))
        self.assertEqual(("RECENT", "PARTIAL", before["dockerCursor"]), self.archive_recovery_status())

        archive = self.fixture / "separate archive"
        archive.mkdir()
        digest = hashlib.sha256(raw).hexdigest()
        self.assertEqual(digest, segment["ingestProof"]["sha256"])
        options = dict(module=module, segment_path=path.name, expected_sha256=digest, max_bytes=len(raw))
        with self.assertRaisesRegex(ArchiveError, "^SEGMENT_NOT_CONFIRMED$"):
            archive_segment(self.output, archive, **options)
        self.assertEqual([], list(archive.iterdir()))

        (self.fixture / "interrupt-at").write_text("store-commit")
        crashed = self.poll()
        self.assertEqual(EXIT_AT_CHECKPOINT, crashed.returncode, crashed.stderr)
        interrupted = read_json(self.capture_state)["modules"][module]
        self.assertEqual(segment, interrupted["segments"][0])
        self.assertEqual(before["dockerCursor"], interrupted["dockerCursor"])
        cursor_file = self.fixture / "store-cursors.json"
        committed_cursor = cursor_file.read_bytes()
        _, position = json.loads(committed_cursor)[0]
        self.assertEqual([path.stat().st_dev, path.stat().st_ino, len(raw), len(raw)], position)
        event_file = self.fixture / "events.jsonl"
        events = event_file.read_bytes()
        self.assertEqual([43], json.loads(events.splitlines()[-1])["records"])
        with self.assertRaisesRegex(ArchiveError, "^SEGMENT_NOT_CONFIRMED$"):
            archive_segment(self.output, archive, **options)
        self.assertEqual([], list(archive.iterdir()))

        if edit is not None or remove_proof:
            original_stat = path.stat()
            if remove_proof:
                checkpoint = read_json(self.capture_state)
                del checkpoint["modules"][module]["segments"][0]["ingestProof"]
                self.capture_state.write_text(json.dumps(checkpoint))
            else:
                offset = 0 if edit == "prefix" else len(prefix)
                original_line = raw[offset:].splitlines(keepends=True)[0]
                replacement = record(99, spans=800 if legacy and edit == "prefix" else 1)
                self.assertEqual(len(original_line), len(replacement))
                with path.open("r+b") as stream:
                    stream.seek(offset)
                    stream.write(replacement)
                os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
                edited_stat = path.stat()
                self.assertEqual((original_stat.st_ino, original_stat.st_size, original_stat.st_mtime_ns),
                                 (edited_stat.st_ino, edited_stat.st_size, edited_stat.st_mtime_ns))
            candidate = path.read_bytes()
            refused = self.poll()
            self.assertEqual(1, refused.returncode, refused.stdout)
            expected_error = ("CAPTURE_SEGMENT_PROOF_MISSING" if remove_proof else
                              "CAPTURE_REPLAY_INPUT_MISSING" if edit == "tail" and not legacy else
                              "CAPTURE_SEGMENT_CHANGED")
            self.assertIn(expected_error, refused.stderr)
            rejected = read_json(self.capture_state)["modules"][module]
            self.assertFalse(rejected["segments"][0]["confirmed"])
            if not remove_proof:
                self.assertEqual(digest, rejected["segments"][0]["ingestProof"]["sha256"])
            self.assertEqual(before["history"], rejected["history"])
            self.assertEqual(committed_cursor, cursor_file.read_bytes())
            self.assertEqual(("FAILED", "PARTIAL", before["dockerCursor"]), self.archive_recovery_status())
            self.assertEqual(candidate, path.read_bytes())
            for approval in {digest, hashlib.sha256(candidate).hexdigest()}:
                with self.assertRaisesRegex(ArchiveError, "^SEGMENT_NOT_CONFIRMED$"):
                    archive_segment(self.output, archive, **dict(options, expected_sha256=approval))
                self.assertEqual([], list(archive.iterdir()))
            if remove_proof:
                return
            path.write_bytes(raw)

        if not legacy:
            self.payload.write_bytes(tail)
            rejected = self.poll()
            self.assertEqual(1, rejected.returncode, rejected.stderr)
            self.assertIn("CAPTURE_REPLAY_INPUT_MISSING", rejected.stderr)
            failed = read_json(self.capture_state)["modules"][module]
            self.assertEqual(segment, failed["segments"][0])
            self.assertEqual(("FAILED", "PARTIAL", before["dockerCursor"]), self.archive_recovery_status())
            with self.assertRaisesRegex(ArchiveError, "^SEGMENT_NOT_CONFIRMED$"):
                archive_segment(self.output, archive, **options)
            self.assertEqual(raw, path.read_bytes())
            self.payload.write_bytes(record(42) + tail)

        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        status, coverage, docker_cursor = self.archive_recovery_status()
        self.assertEqual(("RECENT", "PARTIAL"), (status, coverage))
        self.assertGreater(docker_cursor, before["dockerCursor"])
        recovered = read_json(self.capture_state)["modules"][module]
        self.assertEqual(before["history"], recovered["history"])
        self.assertEqual(partial.get("historicalIntegrity"), recovered.get("historicalIntegrity"))
        self.assertEqual(committed_cursor, cursor_file.read_bytes())
        self.assertFalse(any(json.loads(line)["kind"] == "ingest"
                             for line in event_file.read_bytes()[len(events):].splitlines()))
        self.assertEqual({"status": "VERIFIED", "path": path.name, "sourceSha256": digest,
                          "sourceBytes": len(raw), "archiveSha256": digest, "archiveBytes": len(raw)},
                         archive_segment(self.output, archive, **options))
        self.assertNotIn("backlog", recovered["segments"][0])
        self.assertEqual(raw, path.read_bytes())
        self.assertEqual(raw, (archive / path.name).read_bytes())

    def archive_recovery_status(self):
        status = self.http_status()["modules"][0]
        return status["health"], status["coverage"], status["lastConfirmedDockerUntil"]

    def test_committed_legacy_backlog_can_be_archived_after_restart(self):
        self.check_archive_after_store_commit("report-warehouse", legacy=True)

    def test_committed_active_backlog_requires_replay_proof_before_archive(self):
        self.check_archive_after_store_commit("parcel-indexer", legacy=False)

    def test_changed_legacy_tail_cannot_be_confirmed_after_store_commit(self):
        self.check_archive_after_store_commit("statement-reconciler", legacy=True, edit="tail")

    def test_changed_legacy_prefix_cannot_be_confirmed_after_store_commit(self):
        self.check_archive_after_store_commit("report-projection", legacy=True, edit="prefix")

    def test_changed_active_prefix_from_an_earlier_window_cannot_be_confirmed(self):
        self.check_archive_after_store_commit("dispatch-timeline", legacy=False, edit="prefix")

    def test_changed_active_tail_cannot_be_confirmed_after_store_commit(self):
        self.check_archive_after_store_commit("balance-rollup", legacy=False, edit="tail")

    def test_prior_legacy_backlog_without_proof_cannot_be_confirmed(self):
        self.check_archive_after_store_commit("prior-warehouse", legacy=True, remove_proof=True)

    def test_prior_active_backlog_without_proof_cannot_be_confirmed(self):
        self.check_archive_after_store_commit("prior-ledger", legacy=False, remove_proof=True)

    def test_archive_requires_precommit_proof_and_a_matching_approval(self):
        module = "revenue-rollup"
        self.configure(module)
        payload = record(71) + record(72)
        self.payload.write_bytes(payload)
        captured = self.poll()
        self.assertEqual(0, captured.returncode, captured.stderr)
        state = read_json(self.capture_state)
        segment, = state["modules"][module]["segments"]
        self.assertTrue(segment["confirmed"])
        archive = self.fixture / "archive"
        archive.mkdir()
        original = hashlib.sha256(payload).hexdigest()
        options = dict(module=module, segment_path=segment["path"], max_bytes=len(payload))
        path = self.output / segment["path"]
        candidate = record(99) + record(72)
        with self.assertRaisesRegex(ArchiveError, "^SOURCE_CHANGED$"):
            archive_segment(self.output, archive, **options, expected_sha256=hashlib.sha256(candidate).hexdigest())
        self.assertEqual([], list(archive.iterdir()))

        old = segment.pop("ingestProof")
        old_stamp = segment["acknowledgedStat"]
        segment["acknowledgedStat"] = old_stamp[:4]
        self.capture_state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ArchiveError, "^SEGMENT_NOT_CONFIRMED$"):
            archive_segment(self.output, archive, **options, expected_sha256=original)
        self.assertEqual([], list(archive.iterdir()))

        segment.update(ingestProof=old, acknowledgedStat=old_stamp)
        self.capture_state.write_text(json.dumps(state))
        original_stat = path.stat()
        path.write_bytes(candidate)
        os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        for approval in (original, hashlib.sha256(candidate).hexdigest()):
            with self.assertRaisesRegex(ArchiveError, "^SOURCE_CHANGED$"):
                archive_segment(self.output, archive, **options, expected_sha256=approval)
        self.assertEqual([], list(archive.iterdir()))
        self.assertEqual(candidate, path.read_bytes())

        cursors = (self.fixture / "store-cursors.json").read_bytes()
        refused = self.poll()
        self.assertEqual(1, refused.returncode, refused.stdout)
        self.assertIn("CAPTURE_SEGMENT_CHANGED", refused.stderr)
        self.assertFalse(read_json(self.capture_state)["modules"][module]["segments"][0]["confirmed"])
        self.assertEqual(cursors, (self.fixture / "store-cursors.json").read_bytes())

    def test_fresh_supervisor_refuses_another_socket_for_same_output(self):
        module = "stock-reconciler"
        self.configure(module)
        self.payload.write_bytes(record(11))
        original = self.supervise(max_restarts=0)
        self.wait_for(original, self.capture_state, lambda data: data["modules"][module].get("dockerCursor"))
        self.stop(original)
        checkpoint = self.capture_state.read_bytes()
        segments = {path: path.read_bytes() for path in self.output.glob("*.jsonl")}
        events = (self.fixture / "events.jsonl").read_bytes()
        original_host = self.env["DOCKER_HOST"]

        self.env["DOCKER_HOST"] = "unix://" + str(self.fixture / "other endpoint.sock")
        self.payload.write_bytes(record(92))
        wrong = self.supervise(max_restarts=0)
        _, errors = self.wait_for_exit(wrong)
        self.assertEqual(1, wrong.returncode, errors)
        failed = read_json(self.supervisor_state)
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 0),
                         (failed["status"], failed["reason"], failed["attempt"]))
        standalone = self.poll()
        self.assertEqual(1, standalone.returncode)
        self.assertIn("CAPTURE_CONFIGURATION_CHANGED", standalone.stderr)
        self.assertEqual(checkpoint, self.capture_state.read_bytes())
        self.assertEqual(segments, {path: path.read_bytes() for path in self.output.glob("*.jsonl")})
        self.assertEqual(events, (self.fixture / "events.jsonl").read_bytes())

        real_host = Path(original_host.removeprefix("unix://"))
        alias = self.fixture / "engine-alias.sock"
        alias.symlink_to(real_host)
        self.env["DOCKER_HOST"] = "unix://" + str(alias)
        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        before = json.loads(checkpoint)["modules"][module]
        after = read_json(self.capture_state)["modules"][module]
        self.assertEqual(before["reader"], after["reader"])
        self.assertGreater(after["dockerCursor"], before["dockerCursor"])
        self.assertEqual(record(11) + record(92), next(iter(segments)).read_bytes())

    def test_missing_checkpoint_source_refuses_reuse_and_preserves_old_evidence(self):
        self.configure("task-dispatcher")
        self.payload.write_bytes(record(47))
        started = self.poll()
        self.assertEqual(0, started.returncode, started.stderr)
        checkpoint = read_json(self.capture_state)
        configuration = checkpoint.pop("configuration")
        raw = {path: path.read_bytes() for path in self.output.glob("*.jsonl")}
        events = (self.fixture / "events.jsonl").read_bytes()

        for recorded in ({**checkpoint, "configuration": configuration.rsplit(":", 1)[0]}, checkpoint):
            with self.subTest(has_endpoint_binding="configuration" in recorded):
                self.capture_state.write_text(json.dumps(recorded))
                refused = self.supervise(max_restarts=0)
                _, errors = self.wait_for_exit(refused)
                self.assertEqual(1, refused.returncode, errors)
                state = read_json(self.supervisor_state)
                self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_UNVERIFIED", 0),
                                 (state["status"], state["reason"], state["attempt"]))
                self.assertEqual(recorded, read_json(self.capture_state))
                self.assertEqual(raw, {path: path.read_bytes() for path in self.output.glob("*.jsonl")})
                self.assertEqual(events, (self.fixture / "events.jsonl").read_bytes())

        self.capture_state.unlink()
        orphan = self.poll()
        self.assertEqual(1, orphan.returncode)
        self.assertIn("CAPTURE_CONFIGURATION_UNVERIFIED", orphan.stderr)
        self.assertFalse(self.capture_state.exists())
        self.assertEqual(raw, {path: path.read_bytes() for path in self.output.glob("*.jsonl")})
        self.assertEqual(events, (self.fixture / "events.jsonl").read_bytes())

    def test_same_socket_refuses_replacement_engine_and_missing_identity(self):
        self.configure("invoice-generator")
        first, replacement = record(114), record(115)
        self.payload.write_bytes(first)
        started = self.poll()
        self.assertEqual(0, started.returncode, started.stderr)
        checkpoint = self.capture_state.read_bytes()
        cursors = (self.fixture / "store-cursors.json").read_bytes()
        events = (self.fixture / "events.jsonl").read_bytes()
        segment = next(self.output.glob("*.jsonl"))
        self.payload.write_bytes(replacement)

        for engine, reason in (("separate-engine", "CAPTURE_CONFIGURATION_CHANGED"),
                               ("", "CAPTURE_CONFIGURATION_UNAVAILABLE"),
                               (None, "CAPTURE_CONFIGURATION_UNAVAILABLE")):
            with self.subTest(engine=engine):
                self.engine.write_text(json.dumps(engine))
                rejected = self.poll()
                self.assertEqual(1, rejected.returncode, rejected.stdout)
                self.assertIn(reason, rejected.stderr)
                self.assertEqual(checkpoint, self.capture_state.read_bytes())
                self.assertEqual(cursors, (self.fixture / "store-cursors.json").read_bytes())
                self.assertEqual(events, (self.fixture / "events.jsonl").read_bytes())
                self.assertEqual(first, segment.read_bytes())

        self.engine.write_text(json.dumps("separate-engine"))
        refused = self.supervise(max_restarts=0)
        _, errors = self.wait_for_exit(refused)
        self.assertEqual(1, refused.returncode, errors)
        state = read_json(self.supervisor_state)
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 0),
                         (state["status"], state["reason"], state["attempt"]))
        self.assertEqual(checkpoint, self.capture_state.read_bytes())
        self.assertEqual(cursors, (self.fixture / "store-cursors.json").read_bytes())
        self.assertEqual(events, (self.fixture / "events.jsonl").read_bytes())
        self.assertEqual(first, segment.read_bytes())

        self.engine.write_text(json.dumps("synthetic-engine"))
        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        self.assertEqual(first + replacement, segment.read_bytes())

    def test_engine_replaced_during_log_read_does_not_publish_the_response(self):
        self.configure("balance-materializer")
        first = record(120)
        self.payload.write_bytes(first)
        started = self.poll()
        self.assertEqual(0, started.returncode, started.stderr)
        cursor = self.http_status()["modules"][0]["lastConfirmedDockerUntil"]
        cursors = (self.fixture / "store-cursors.json").read_bytes()
        self.payload.write_bytes(record(121))
        (self.fixture / "replace-engine-during-read.json").write_text(json.dumps("different-engine"))

        rejected = self.poll()
        self.assertEqual(1, rejected.returncode, rejected.stdout)
        self.assertIn("CAPTURE_CONFIGURATION_CHANGED", rejected.stderr)
        self.assertEqual(cursors, (self.fixture / "store-cursors.json").read_bytes())
        self.assertEqual(first, next(self.output.glob("*.jsonl")).read_bytes())
        status = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", "PARTIAL", cursor),
                         (status["health"], status["coverage"], status["lastConfirmedDockerUntil"]))

    def test_http_distinguishes_retention_warning_failure_and_stale_heartbeat(self):
        module = "replenishment-worker"
        self.configure(module)
        self.payload.write_bytes(record(20))
        options = ("--retained-bytes", str(len(record(20)) + 1))
        initial = self.poll(*options)
        self.assertEqual(0, initial.returncode, initial.stderr)
        ready = self.http_status()["modules"][0]
        self.assertEqual(("RECENT", "NEAR_LIMIT", 1, None), (ready["health"], ready["retention"]["status"],
                                                           ready["retention"]["remainingBytes"], ready["failureReason"]))
        cursor = ready["lastConfirmedDockerUntil"]
        segment = next(self.output.glob("*.jsonl"))
        self.payload.write_bytes(record(21))
        rejected = self.poll(*options)
        self.assertEqual(1, rejected.returncode)
        failed = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", "RAW_RETENTION_LIMIT", cursor),
                         (failed["health"], failed["failureReason"], failed["lastConfirmedDockerUntil"]))
        self.assertEqual(record(20), segment.read_bytes())
        stale_at = datetime.datetime.fromisoformat(failed["heartbeatAt"]) + datetime.timedelta(seconds=31)
        stale = self.http_status(now=lambda: stale_at)["modules"][0]
        self.assertEqual(("STALE", "FAILED", cursor),
                         (stale["health"], stale["lastStatus"], stale["lastConfirmedDockerUntil"]))
        self.assertNotIn(str(self.fixture), json.dumps(stale))

    def test_replay_refuses_an_incomplete_or_changed_window_then_recovers(self):
        module = "export-scheduler"
        self.configure(module)
        first, kept, deferred = [record(number) for number in (70, 71, 72)]
        self.payload.write_bytes(first)
        initial = self.poll()
        self.assertEqual(0, initial.returncode, initial.stderr)
        cursor = self.http_status()["modules"][0]["lastConfirmedDockerUntil"]
        segment = next(self.output.glob("*.jsonl"))

        self.payload.write_bytes(kept + deferred)
        full = self.poll("--retained-bytes", str(len(first + kept)))
        self.assertEqual(1, full.returncode)
        self.assertIn("RAW_RETENTION_LIMIT", full.stderr)
        self.assertEqual(first + kept, segment.read_bytes())
        capped = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", "RAW_RETENTION_LIMIT", "AT_LIMIT", cursor),
                         (capped["health"], capped["failureReason"], capped["retention"]["status"],
                          capped["lastConfirmedDockerUntil"]))
        blocked = read_json(self.capture_state)["modules"][module]
        window = blocked["dockerReplay"]
        self.assertEqual(cursor, window["from"])

        for payload, reason in (
            (deferred, "CAPTURE_REPLAY_INPUT_MISSING"),
            (kept, "CAPTURE_REPLAY_INPUT_CHANGED"),
            (kept + record(73), "CAPTURE_REPLAY_INPUT_CHANGED"),
        ):
            with self.subTest(payload=payload):
                self.payload.write_bytes(payload)
                rejected = self.poll()
                self.assertEqual(1, rejected.returncode, rejected.stdout)
                self.assertIn(reason, rejected.stderr)
                failed = self.http_status()["modules"][0]
                self.assertEqual(("FAILED", "PARTIAL", cursor),
                                 (failed["health"], failed["coverage"], failed["lastConfirmedDockerUntil"]))
                self.assertEqual("UNCLASSIFIED_FAILURE", failed["failureReason"])
                current = read_json(self.capture_state)["modules"][module]
                self.assertEqual(window, current["dockerReplay"])
                self.assertEqual(blocked["history"], current["history"])
                self.assertEqual(first + kept, segment.read_bytes())

        self.payload.write_bytes(kept + deferred)
        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        self.assertEqual(first + kept + deferred, segment.read_bytes())
        recovered = self.http_status()["modules"][0]
        self.assertEqual("RECENT", recovered["health"])
        self.assertEqual(window["until"], recovered["lastConfirmedDockerUntil"])
        self.assertNotIn("dockerReplay", read_json(self.capture_state)["modules"][module])
        self.assertEqual(len(first + kept + deferred), read_json(self.fixture / "store-cursors.json")[0][1][2])

        self.payload.write_bytes(b"")
        quiet = self.poll()
        self.assertEqual(0, quiet.returncode, quiet.stderr)
        healthy = self.http_status()["modules"][0]
        self.assertEqual(("CURRENT", "PARTIAL"), (healthy["lastStatus"], healthy["coverage"]))
        self.assertGreater(healthy["lastConfirmedDockerUntil"], window["until"])
        self.assertEqual(blocked["history"], read_json(self.capture_state)["modules"][module]["history"])

    def test_edited_pending_line_is_rejected_before_the_store_cursor_moves(self):
        module = "document-indexer"
        self.configure(module)
        first, kept, deferred, unrelated = [record(number) for number in (51, 52, 53, 54)]
        self.payload.write_bytes(first)
        started = self.poll()
        self.assertEqual(0, started.returncode, started.stderr)
        cursor = self.http_status()["modules"][0]["lastConfirmedDockerUntil"]
        cursors = (self.fixture / "store-cursors.json").read_bytes()
        self.payload.write_bytes(kept + deferred)
        capped = self.poll("--retained-bytes", str(len(first + kept)))
        self.assertEqual(1, capped.returncode)
        self.assertIn("RAW_RETENTION_LIMIT", capped.stderr)
        blocked = read_json(self.capture_state)["modules"][module]
        segment = next(self.output.glob("*.jsonl"))
        self.assertEqual(first + kept, segment.read_bytes())
        inode = segment.stat().st_ino
        previous_ingests = (self.fixture / "events.jsonl").read_text().count('"kind": "ingest"')

        for substitute in (unrelated, deferred):
            with self.subTest(substitute=substitute):
                self.assertEqual(len(kept), len(substitute))
                with segment.open("r+b") as stream:
                    stream.seek(len(first))
                    stream.write(substitute)
                self.assertEqual(inode, segment.stat().st_ino)
                rejected = self.poll()
                self.assertEqual(1, rejected.returncode, rejected.stdout)
                self.assertIn("CAPTURE_REPLAY_INPUT_MISSING", rejected.stderr)
                current = read_json(self.capture_state)["modules"][module]
                self.assertEqual(blocked["segments"], current["segments"])
                self.assertEqual(blocked["dockerReplay"], current["dockerReplay"])
                self.assertEqual(blocked["history"], current["history"])
                self.assertEqual(cursors, (self.fixture / "store-cursors.json").read_bytes())
                self.assertEqual(previous_ingests, (self.fixture / "events.jsonl").read_text().count('"kind": "ingest"'))
                self.assertEqual(first + substitute, segment.read_bytes())
                status = self.http_status()["modules"][0]
                self.assertEqual(("FAILED", "PARTIAL", cursor),
                                 (status["health"], status["coverage"], status["lastConfirmedDockerUntil"]))

        with segment.open("r+b") as stream:
            stream.seek(len(first))
            stream.write(kept)
        self.env["CAPTURE_CONTAINER"] = "new-live-container"
        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        self.assertEqual(first + kept + deferred, segment.read_bytes())
        status = self.http_status()["modules"][0]
        self.assertEqual(("RECENT", "PARTIAL", blocked["dockerReplay"]["until"]),
                         (status["health"], status["coverage"], status["lastConfirmedDockerUntil"]))
        events = [json.loads(line) for line in (self.fixture / "events.jsonl").read_text().splitlines()]
        last_read = next(event for event in reversed(events) if event["kind"] == "read")
        self.assertEqual(blocked["dockerReplay"]["container"], last_read["container"])
        self.assertEqual(len(first + kept + deferred), read_json(self.fixture / "store-cursors.json")[0][1][2])

    def test_same_length_pending_edit_during_docker_wait_cannot_be_ingested(self):
        module = "route-history"
        self.configure(module)
        first, kept, deferred = [record(number) for number in (11, 12, 13)]
        self.payload.write_bytes(first + b"{malformed\n")
        started = self.poll()
        self.assertEqual(0, started.returncode, started.stderr)
        self.payload.write_bytes(kept + deferred)
        capped = self.poll("--retained-bytes", str(len(first + kept)))
        self.assertEqual(1, capped.returncode)
        self.assertIn("RAW_RETENTION_LIMIT", capped.stderr)
        blocked = read_json(self.capture_state)["modules"][module]
        cursors = (self.fixture / "store-cursors.json").read_bytes()
        events = (self.fixture / "events.jsonl").read_bytes()
        segment = next(self.output.glob("*.jsonl"))
        original = segment.stat()
        self.assertEqual(first + kept, segment.read_bytes())
        self.assertEqual(len(kept), len(deferred))

        process = subprocess.Popen(self.poll_command(), cwd=ROOT,
                                   env=dict(self.env, WAIT_IN_DOCKER="1"),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.cleanup_process, process)
        release = self.fixture / "release-log-read"
        try:
            deadline = time.monotonic() + 5
            while not (self.fixture / "log-read-started").exists():
                self.assertIsNone(process.poll(), "Collector exited before waiting for Docker")
                self.assertLess(time.monotonic(), deadline, "Docker did not start the replay read")
                time.sleep(0.02)
            with segment.open("r+b") as stream:
                stream.seek(len(first))
                stream.write(deferred)
            os.utime(segment, ns=(original.st_atime_ns, original.st_mtime_ns))
            edited = segment.stat()
            self.assertEqual((original.st_ino, original.st_size, original.st_mtime_ns),
                             (edited.st_ino, edited.st_size, edited.st_mtime_ns))
        finally:
            release.touch()
        output, errors = process.communicate(timeout=10)
        self.assertEqual(1, process.returncode, output)
        self.assertIn("CAPTURE_REPLAY_UNVERIFIED", errors)
        self.assertEqual(cursors, (self.fixture / "store-cursors.json").read_bytes())
        self.assertEqual(events, (self.fixture / "events.jsonl").read_bytes())
        self.assertEqual(first + deferred, segment.read_bytes())
        failed = read_json(self.capture_state)["modules"][module]
        for field in ("dockerCursor", "dockerReplay", "history", "segments"):
            self.assertEqual(blocked[field], failed[field], field)
        status = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", "PARTIAL", blocked["dockerCursor"]),
                         (status["health"], status["coverage"], status["lastConfirmedDockerUntil"]))

        with segment.open("r+b") as stream:
            stream.seek(len(first))
            stream.write(kept)
        self.env.update(WAIT_IN_DOCKER="1", EXPECT_FROZEN_OFFSET=f"{len(first)},{len(first + kept)}")
        recovered = self.poll()
        self.assertEqual(0, recovered.returncode, recovered.stderr)
        self.assertEqual(first + kept + deferred, segment.read_bytes())
        final = read_json(self.capture_state)["modules"][module]
        self.assertEqual(blocked["dockerReplay"]["until"], final["dockerCursor"])
        self.assertEqual(blocked["history"], final["history"])
        self.assertNotIn("dockerReplay", final)
        recovered_events = (self.fixture / "events.jsonl").read_bytes()[len(events):]
        ingests = [item for line in recovered_events.splitlines() if (item := json.loads(line))["kind"] == "ingest"]
        self.assertEqual([[12], [13]], [item["records"] for item in ingests])
        _, position = read_json(self.fixture / "store-cursors.json")[0]
        self.assertEqual([original.st_dev, original.st_ino, len(first + kept + deferred)], position[:3])

    def replay_with_injected_edit(self, module, fault, *, drain=None):
        self.configure(module)
        first, kept, deferred = [record(number) for number in (11, 12, 13)]
        tail = record(14, spans=800 if drain == "span" else 1) if drain else b""
        self.payload.write_bytes(first + b"{malformed\n")
        initial = self.poll()
        self.assertEqual(0, initial.returncode, initial.stderr)
        segment = next(self.output.glob("*.jsonl"))
        original = segment.stat()
        self.payload.write_bytes(kept + deferred + tail)
        capped = self.poll("--retained-bytes", str(len(first + kept)))
        self.assertEqual(1, capped.returncode)
        self.assertIn("RAW_RETENTION_LIMIT", capped.stderr)
        blocked = read_json(self.capture_state)["modules"][module]
        self.assertEqual(first + kept, segment.read_bytes())

        after_append = fault == "MUTATE_AFTER_APPEND"
        committed_kept = after_append or fault == "MUTATE_DURING_INGEST"
        self.env[fault] = "13" if after_append else "12"
        if drain == "rotation":
            self.env["ACTIVE_BYTES"] = str(len(first + kept + deferred))
        rejected = self.poll()
        self.assertEqual(1, rejected.returncode, rejected.stdout)
        self.assertIn("CAPTURE_REPLAY_UNVERIFIED", rejected.stderr)
        tampered = first + (kept + record(99) if after_append else record(99))
        self.assertEqual(tampered, segment.read_bytes())
        read_offset = len(first + kept) if committed_kept else len(first)
        _, position = read_json(self.fixture / "store-cursors.json")[0]
        self.assertEqual([original.st_dev, original.st_ino, read_offset], position[:3])
        current = read_json(self.capture_state)["modules"][module]
        self.assertEqual(blocked["history"], current["history"])
        extent = blocked["dockerReplay"]["segments"][segment.name]
        expected_window = dict(blocked["dockerReplay"], segments={segment.name: dict(extent, end=len(tampered))})
        self.assertEqual(expected_window, current["dockerReplay"])
        status = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", "PARTIAL", blocked["dockerCursor"]),
                         (status["health"], status["coverage"], status["lastConfirmedDockerUntil"]))
        self.assertNotIn("CAPTURE_REPLAY_UNVERIFIED", json.dumps(status))
        events = self.fixture / "events.jsonl"
        ingests = [item["records"] for line in events.read_text().splitlines()
                   if (item := json.loads(line))["kind"] == "ingest"]
        self.assertEqual([[11], [12]] if committed_kept else [[11]], ingests)

        with segment.open("r+b") as stream:
            stream.seek(len(tampered) - len(record(99)))
            stream.write(deferred if after_append else kept)
        self.env.pop(fault)
        recovered = self.poll()
        self.assertEqual(0, recovered.returncode, recovered.stderr)
        paths = sorted(self.output.glob("*.jsonl"))
        self.assertEqual([first + kept + deferred, tail] if drain == "rotation" else [first + kept + deferred + tail],
                         [path.read_bytes() for path in paths])
        current = read_json(self.capture_state)["modules"][module]
        self.assertNotIn("dockerReplay", current)
        self.assertEqual(blocked["history"], current["history"])
        status = self.http_status()["modules"][0]
        self.assertEqual(("RECENT", "PARTIAL", expected_window["until"]),
                         (status["health"], status["coverage"], status["lastConfirmedDockerUntil"]))
        numbers = [number for line in events.read_text().splitlines()
                   if (item := json.loads(line))["kind"] == "ingest" for number in item["records"]]
        self.assertEqual([11, 12, 13, 14] if drain else [11, 12, 13], numbers)

    def test_new_replay_line_is_checked_before_final_drain(self):
        self.replay_with_injected_edit("queue-retention", "MUTATE_AFTER_APPEND")

    def test_new_replay_line_is_checked_before_rotation_drain(self):
        self.replay_with_injected_edit("archive-catalog", "MUTATE_AFTER_APPEND", drain="rotation")

    def test_new_replay_line_is_checked_before_span_budget_drain(self):
        self.replay_with_injected_edit("rule-evaluator", "MUTATE_AFTER_APPEND", drain="span")

    def test_replay_preflight_refuses_an_edit_after_preparing_frozen_lines(self):
        self.replay_with_injected_edit("usage-history", "MUTATE_DURING_READER")

    def test_late_edit_preserves_only_the_batch_committed_from_frozen_lines(self):
        self.replay_with_injected_edit("shipment-projection", "MUTATE_DURING_INGEST")

    def test_empty_retry_cannot_confirm_window_with_no_durable_records(self):
        module = "ledger-projector"
        self.configure(module)
        self.payload.write_bytes(b"")
        initial = self.poll()
        self.assertEqual(0, initial.returncode, initial.stderr)
        cursor = self.http_status()["modules"][0]["lastConfirmedDockerUntil"]
        source = b"log from telemetry\n" + record(81).rstrip(b"\n")
        self.payload.write_bytes(source)
        full = self.poll("--retained-bytes", "1")
        self.assertEqual(1, full.returncode)
        self.assertIn("RAW_RETENTION_LIMIT", full.stderr)
        self.assertFalse(list(self.output.glob("*.jsonl")))

        self.payload.write_bytes(b"")
        rejected = self.poll()
        self.assertEqual(1, rejected.returncode, rejected.stdout)
        self.assertIn("CAPTURE_REPLAY_INPUT_CHANGED", rejected.stderr)
        failed = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", cursor), (failed["health"], failed["lastConfirmedDockerUntil"]))
        self.assertFalse(list(self.output.glob("*.jsonl")))

        self.payload.write_bytes(source)
        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        self.assertEqual(record(81), next(self.output.glob("*.jsonl")).read_bytes())

    def test_older_open_checkpoint_without_input_fingerprint_stays_unconfirmed(self):
        module = "delay-watch"
        self.configure(module)
        self.payload.write_bytes(record(91))
        full = self.poll("--retained-bytes", "1")
        self.assertEqual(1, full.returncode)
        self.assertIn("RAW_RETENTION_LIMIT", full.stderr)
        checkpoint = read_json(self.capture_state)
        window = checkpoint["modules"][module]["dockerReplay"]
        window.pop("inputSha256", None)
        self.capture_state.write_text(json.dumps(checkpoint))

        rejected = self.poll()
        self.assertEqual(1, rejected.returncode, rejected.stdout)
        self.assertIn("CAPTURE_REPLAY_UNVERIFIED", rejected.stderr)
        failed = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", None), (failed["health"], failed["lastConfirmedDockerUntil"]))
        self.assertEqual(window, read_json(self.capture_state)["modules"][module]["dockerReplay"])
        self.assertFalse(list(self.output.glob("*.jsonl")))

    def test_abandoned_container_window_is_visible_after_polling_another_container(self):
        module = "pipeline-agent"
        self.configure(module)
        first, deferred = record(131), record(132)
        self.payload.write_bytes(first)
        initial = self.poll()
        self.assertEqual(0, initial.returncode, initial.stderr)

        self.env["CAPTURE_CONTAINER"] = "temporary-replacement"
        self.payload.write_bytes(deferred)
        full = self.poll("--retained-bytes", str(len(first)))
        self.assertEqual(1, full.returncode)
        self.assertIn("RAW_RETENTION_LIMIT", full.stderr)
        abandoned = read_json(self.capture_state)["modules"][module]["dockerReplay"]

        self.env.pop("CAPTURE_CONTAINER")
        self.payload.write_bytes(b"")
        resumed = self.poll()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        after = read_json(self.capture_state)["modules"][module]
        self.assertEqual({"status": "UNVERIFIED", "reason": "CAPTURE_REPLAY_CONTAINER_CHANGED",
                          "from": abandoned["from"], "to": abandoned["until"]}, after["history"][-1])
        self.assertNotIn("dockerReplay", after)
        status = self.http_status()["modules"][0]
        self.assertEqual(("CURRENT", "PARTIAL"), (status["lastStatus"], status["coverage"]))
        self.assertEqual(first, next(self.output.glob("*.jsonl")).read_bytes())

    def test_torn_append_fails_without_reading_past_the_checkpoint(self):
        self.configure("queue-metrics")
        first, next_record = record(7), record(8)
        self.payload.write_bytes(first)
        result = self.poll()
        self.assertEqual(0, result.returncode, result.stderr)
        cursor = self.http_status()["modules"][0]["lastConfirmedDockerUntil"]

        self.payload.write_bytes(next_record)
        (self.fixture / "interrupt-at").write_text("torn-write")
        interrupted = self.poll()
        self.assertEqual(EXIT_AT_CHECKPOINT, interrupted.returncode, interrupted.stderr)
        events = (self.fixture / "events.jsonl").read_bytes()

        rejected = self.poll()
        self.assertEqual(1, rejected.returncode)
        self.assertIn("CAPTURE_APPEND_UNVERIFIED", rejected.stderr)
        self.assertEqual(first + next_record[:7], next(self.output.glob("*.jsonl")).read_bytes())
        self.assertEqual(events, (self.fixture / "events.jsonl").read_bytes())
        failed = self.http_status()["modules"][0]
        self.assertEqual(("FAILED", cursor), (failed["health"], failed["lastConfirmedDockerUntil"]))

    def wait_for_exit(self, process):
        # On the vulnerable code the new supervisor instead adopts the output.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and process.poll() is None:
            if self.supervisor_state.exists():
                state = read_json(self.supervisor_state)
                if state["supervisorPid"] == process.pid and state["status"] == "RUNNING":
                    self.fail("A different Docker source launched a collector for the existing output")
            time.sleep(0.02)
        return process.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
