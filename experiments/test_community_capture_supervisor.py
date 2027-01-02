"""Process and public HTTP regressions for the local capture supervisor."""
import datetime
import fcntl
import hashlib
from http.client import HTTPResponse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

from jjamtong.tools.evidence_web.server import Handler
from jjamtong.tools.service_analysis.__main__ import QUERY_CONTRACT, SERVICE_ROUTES
from jjamtong.tools.service_analysis.collection_status import CollectionStatusWorkspace


ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR = "experiments.community_capture_supervisor"
COLLECTOR = "experiments.community_msa"
STATUS_ROUTE = "/api/service/collection-status"

# Keep the process, capture reader, files and API real. Stub the two external
# services at their boundaries with an in-memory trace store and a Docker CLI.
STORE_STUB = """\
import json
import os
from pathlib import Path
import sys
from types import ModuleType

from experiments.test_community_capture import Store

class LocalStore(Store):
    def __init__(self, dsn):
        assert dsn == "synthetic-offline"
        super().__init__()

    def initialize(self):
        fixture = Path(os.environ["CAPTURE_FIXTURE"])
        with (fixture / "starts").open("a") as log:
            print(os.getpid(), file=log)
        replacement = fixture / "replace-compose-during-init"
        if replacement.exists():
            Path(replacement.read_text()).write_text('{"name":"late-config","services":{}}')
        dotenv = fixture / "replace-dotenv-during-init"
        if dotenv.exists():
            Path(dotenv.read_text()).write_text("COMPOSE_PROJECT_NAME=late-stack\\n")
        docker_context = fixture / "replace-docker-context-during-init"
        if docker_context.exists():
            path, metadata = json.loads(docker_context.read_text())
            Path(path).write_text(json.dumps(metadata))
        if (fixture / "clean-exit").exists():
            raise SystemExit(0)
        if (fixture / "reject-init").exists():
            raise RuntimeError("synthetic store unavailable")

adapter = ModuleType("jjamtong.collectors.trace_ingest.ingest")
adapter.TraceIngest = LocalStore
sys.modules[adapter.__name__] = adapter
"""
DOCKER_STUB = """\
#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import time

args = sys.argv[1:]
if args[:1] == ["--host"]:
    host = args[1]
    args = args[2:]
else:
    docker_config = Path(os.environ["DOCKER_CONFIG"])
    config = docker_config / "config.json"
    current = json.loads(config.read_text()).get("currentContext") if config.exists() else None
    context = os.environ.get("DOCKER_CONTEXT") or current
    if os.environ.get("DOCKER_HOST") or context in (None, "default"):
        host = os.environ.get("DOCKER_HOST") or "unix:///var/run/docker.sock"
    else:
        key = hashlib.sha256(context.encode()).hexdigest()
        metadata = json.loads((docker_config / "contexts" / "meta" / key / "meta.json").read_text())
        host = metadata.get("Endpoints", {}).get("docker", {}).get("Host")

if args == ["context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"]:
    print(json.dumps(host))
    sys.exit(0)

if args == ["info", "--format", "{{json .ID}}"]:
    print(json.dumps("synthetic-supervisor-engine"))
    sys.exit(0)

if args[:2] == ["compose", "-f"]:
    if "config" in args and os.environ.get("JJAMTONG_TEST_COMPOSE"):
        executable = os.environ["JJAMTONG_TEST_COMPOSE"]
        os.execv(executable, [executable, *args[1:]])
    if args[2] == "-":
        assert args[3] == "--project-directory"
        directory = Path(args[4])
        config = json.load(sys.stdin)
        command = args[5:]
    else:
        path = Path(args[2])
        directory = path.parent
        config = json.loads(path.read_text())
        command = args[3:]
    assert directory.is_dir()
    dotenv = directory / ".env"
    values = dict(line.split("=", 1) for line in dotenv.read_text().splitlines()) if dotenv.exists() else {}
    project = os.environ.get("COMPOSE_PROJECT_NAME", values.get("COMPOSE_PROJECT_NAME", config["name"]))
    if command[0] == "--project-name":
        project = command[1]
        command = command[2:]
    if command[:3] == ["config", "--format", "json"]:
        services = config["services"]
        for service in services.values():
            for filename in service.pop("env_file", []):
                service["environment"] = dict(line.split("=", 1) for line in
                                              (directory / filename).read_text().splitlines())
        if command[3:]:
            assert command[3] == "--"
            config["services"] = {module: services[module] for module in command[4:]}
        config["name"] = project
        print(json.dumps(config))
        sys.exit(0)
    assert command[:2] == ["ps", "-q"]
    assert args[-1] in config["services"]
    fixture = Path(os.environ["CAPTURE_FIXTURE"])
    with (fixture / "compose-reads").open("a") as log:
        print(json.dumps({"directory": str(directory), "name": project, "host": host}), file=log)
    if (fixture / "reject-compose-ps").exists():
        print("synthetic connection refused: " + host, file=sys.stderr)
        sys.exit(3)
    print(project + "-container-" + args[-1])
elif args[0] == "logs":
    fixture = Path(os.environ["CAPTURE_FIXTURE"])
    with (fixture / "reads").open("a") as log:
        print(json.dumps({"pid": os.getppid(), "args": args, "host": host}), file=log)
    if (fixture / "block-logs").exists():
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with (fixture / ("docker-heartbeat-" + str(os.getpid()))).open("ab", buffering=0) as log:
            while True:
                log.write(b".")
                time.sleep(0.02)
    if (fixture / "reject-logs").exists():
        sys.exit(3)
    print(json.dumps({"resource": {"container": args[-1]}, "scopeSpans": [{"spans": [{}]}]}))
else:
    sys.exit(4)
"""


class CommunityCaptureSupervisorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="capture-supervisor-")
        self.addCleanup(temporary.cleanup)
        self.fixture = Path(temporary.name).resolve()
        bin_dir = self.fixture / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        docker = bin_dir / "docker"
        docker.write_text(DOCKER_STUB)
        docker.chmod(0o700)
        (self.fixture / "sitecustomize.py").write_text(STORE_STUB)
        base_env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("COMPOSE_", "DOCKER_"))}
        self.env = dict(base_env, PYTHONPATH=os.pathsep.join((str(self.fixture), str(ROOT))),
                        PYTHONDONTWRITEBYTECODE="1",
                        DOCKER_CONFIG=str(self.fixture / "docker preferences"),
                        JJAMTONG_EVIDENCE_DSN="synthetic-offline", CAPTURE_FIXTURE=str(self.fixture),
                        PATH=str(bin_dir) + os.pathsep + os.defpath)
        for name in ("LOCK_FD", "WORK_FD", "CONFIGURATION"):
            self.env.pop("JJAMTONG_CAPTURE_" + name, None)
        self.output = self.fixture / "output with spaces" / "capture"
        self.output.mkdir(parents=True)
        self.status = self.output / "capture-supervisor.json"
        self.capture_state = self.output / "capture-state.json"
        self.module = "warehouse-events"
        self.configure(self.fixture / "independent state", [self.module])

    def configure(self, state, modules):
        state.mkdir(parents=True, exist_ok=True)
        self.config_dir = state
        (state / "compose.json").write_text(json.dumps({
            "name": "original-stack", "services": {name: {"image": "busybox"} for name in modules},
        }))
        (state / "telemetry.json").write_text(json.dumps({name: {"sha256": "b" * 64} for name in modules}))
        pages = {name: {"tenant": "synthetic", "sourceId": "stream-" + name,
                        "ref": {"runId": "analysis-" + name, "indexSha256": "a" * 64}}
                 for name in modules}
        (self.output / "integration.json").write_text(json.dumps({"state": str(state), "pages": pages}))

    @staticmethod
    def docker_context_metadata(name, host):
        return {"Name": name, "Endpoints": {"docker": {"Host": host}}}

    def docker_context(self, name, host):
        key = hashlib.sha256(name.encode()).hexdigest()
        path = Path(self.env["DOCKER_CONFIG"]) / "contexts" / "meta" / key / "meta.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.docker_context_metadata(name, host)))
        return path

    def select_current_docker_context(self, name):
        path = Path(self.env["DOCKER_CONFIG"]) / "config.json"
        path.write_text(json.dumps({"currentContext": name}))

    def assert_docker_reads_use_host(self, expected_host):
        for name in ("compose-reads", "reads"):
            calls = (self.fixture / name).read_text().splitlines()
            self.assertEqual({expected_host}, {json.loads(call)["host"] for call in calls})

    @staticmethod
    def command(module, *arguments):
        return [sys.executable, "-B", "-m", module, *arguments]

    def launch(self, *arguments):
        process = subprocess.Popen(self.command(*arguments), cwd=ROOT, env=self.env, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.cleanup_process, process)
        return process

    @staticmethod
    def cleanup_process(process):
        if process.poll() is None:
            process.terminate()
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)

    def run_command(self, *arguments, **kwargs):
        return subprocess.run(self.command(*arguments), cwd=ROOT, env=kwargs.pop("env", self.env),
                              capture_output=True, text=True, timeout=10, **kwargs)

    def supervise(self, *options):
        return self.launch(SUPERVISOR, "--output", str(self.output), *options)

    def wait_for(self, path, predicate):
        deadline = time.monotonic() + 10
        observed = None
        while time.monotonic() < deadline:
            try:
                observed = json.loads(path.read_text())
            except FileNotFoundError:
                pass
            else:
                if predicate(observed):
                    return observed
            time.sleep(0.02)
        self.fail(f"Expected state in {path.name}, observed {observed!r}")

    def collection_status(self):
        # Exercise the real route, handler and serialization over local IPC.
        server = SimpleNamespace(workspace=CollectionStatusWorkspace(object(), self.capture_state),
                                 scheme="http", authorities={"localhost"}, accounts=None, history_hook=None,
                                 query_contract=QUERY_CONTRACT, assets={}, routes=SERVICE_ROUTES, query_for=None)
        client, peer = socket.socketpair()
        with client, peer:
            client.settimeout(5)
            client.sendall(f"GET {STATUS_ROUTE} HTTP/1.0\r\nHost: localhost\r\n\r\n".encode())
            Handler(peer, ("localhost", 0), server)
            with HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(200, response.status)
                self.assertEqual(QUERY_CONTRACT, response.getheader("X-JJAM-TONG-Query-Contract"))
                return json.load(response)

    def stop(self, process, signum):
        process.send_signal(signum)
        _, stderr = process.communicate(timeout=10)
        self.assertEqual(0, process.returncode, stderr)
        status = json.loads(self.status.read_text())
        self.assertEqual(("STOPPED", "STOP_REQUESTED", None),
                         (status["status"], status["reason"], status["childPid"]))
        return status

    def blocked_docker(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            for path in self.fixture.glob("docker-heartbeat-*"):
                if path.stat().st_size:
                    self.addCleanup(self.kill_blocked_docker, int(path.name.rsplit("-", 1)[1]))
                    return path
            time.sleep(0.02)
        self.fail("Docker double never entered its blocking read")

    @staticmethod
    def kill_blocked_docker(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def assert_docker_stopped(self, heartbeat, baseline=None):
        if baseline is None:
            baseline = heartbeat.stat().st_size
        time.sleep(0.15)
        self.assertEqual(baseline, heartbeat.stat().st_size, "Docker outlived its collector attempt")

    def test_crashed_collector_cleans_up_blocked_docker_before_retrying(self):
        control = self.fixture / "block-logs"
        control.touch()
        process = self.supervise("--max-restarts", "1")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        heartbeat = self.blocked_docker()
        running = self.collection_status()
        self.assertEqual("RECENT", running["status"])
        self.assertEqual("UNKNOWN", running["modules"][0]["coverage"])
        self.assertIsNone(running["modules"][0]["lastConfirmedDockerUntil"])
        control.unlink()

        os.kill(first["childPid"], signal.SIGKILL)
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        baseline = heartbeat.stat().st_size
        self.wait_for(self.status, lambda state: state["status"] == "RUNNING" and state["attempt"] == 2)
        self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        self.assert_docker_stopped(heartbeat, baseline)
        self.assertIsNotNone(self.collection_status()["modules"][0]["lastConfirmedDockerUntil"])
        self.stop(process, signal.SIGTERM)

    def test_stop_cleans_up_docker_that_ignores_sigterm(self):
        (self.fixture / "block-logs").touch()
        process = self.supervise("--max-restarts", "2")
        heartbeat = self.blocked_docker()
        self.assertEqual(1, self.stop(process, signal.SIGTERM)["attempt"])
        self.assert_docker_stopped(heartbeat)
        self.assertEqual(1, len((self.fixture / "starts").read_text().splitlines()))
        self.assertIsNone(self.collection_status()["modules"][0]["lastConfirmedDockerUntil"])
        self.assertFalse(list(self.output.glob("*.jsonl")))

    def test_retry_refuses_replaced_receipt_without_adopting_new_modules(self):
        process = self.supervise("--max-restarts", "2")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        os.kill(first["childPid"], signal.SIGKILL)
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        checkpoint = self.capture_state.read_bytes()
        self.configure(self.fixture / "other stack" / "revision 2", ["payments-projector", "alert-router"])

        _, stderr = process.communicate(timeout=5)
        self.assertEqual(1, process.returncode, stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 1),
                         (failure["status"], failure["reason"], failure["attempt"]))
        self.assertEqual(1, len((self.fixture / "starts").read_text().splitlines()))
        self.assertEqual(checkpoint, self.capture_state.read_bytes())
        self.assertEqual([self.module], [item["module"] for item in self.collection_status()["modules"]])

    def test_running_attempt_uses_checked_compose_and_retry_refuses_changed_file(self):
        process = self.supervise("--max-restarts", "1")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        original = self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        cursor = original["modules"][self.module]["dockerCursor"]
        compose = self.config_dir / "compose.json"
        compose.write_text(json.dumps({"name": "replaced-stack", "services": {"other-service": {}}}))
        self.wait_for(self.capture_state, lambda state: (
            datetime.datetime.fromisoformat(state["modules"][self.module]["dockerCursor"])
            > datetime.datetime.fromisoformat(cursor)))
        calls = [json.loads(line) for line in (self.fixture / "compose-reads").read_text().splitlines()]
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual({(str(self.config_dir), "original-stack")},
                         {(call["directory"], call["name"]) for call in calls})
        self.assertEqual("PARTIAL", self.collection_status()["modules"][0]["coverage"])
        os.kill(first["childPid"], signal.SIGKILL)
        _, stderr = process.communicate(timeout=5)
        self.assertEqual(1, process.returncode, stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 1),
                         (failure["status"], failure["reason"], failure["attempt"]))

    def test_project_dotenv_cannot_switch_running_or_restarted_capture(self):
        project = self.fixture / "worker stack" / "different cwd from project"
        self.configure(project, [self.module])
        dotenv = project / ".env"
        dotenv.write_text("COMPOSE_PROJECT_NAME=first-namespace\n")
        process = self.supervise("--max-restarts", "1")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        initial = self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        self.assertEqual("first-namespace-container-" + self.module, initial["modules"][self.module]["container"])

        dotenv.write_text("COMPOSE_PROJECT_NAME=second-namespace\n")
        running = self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor")
                                != initial["modules"][self.module]["dockerCursor"])
        self.assertEqual(initial["modules"][self.module]["container"], running["modules"][self.module]["container"])
        dotenv.write_text("COMPOSE_PROJECT_NAME=first-namespace\n")
        os.kill(first["childPid"], signal.SIGKILL)
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        dotenv.write_text("COMPOSE_PROJECT_NAME=third-namespace\n")
        self.assert_retry_refuses_configuration_drift(process)

    def test_retry_refuses_service_env_file_drift_without_project_rename(self):
        self.configure(self.fixture / "tenants" / "active", ["delivery-indexer", self.module])
        compose = self.config_dir / "compose.json"
        model = json.loads(compose.read_text())
        environment = self.config_dir / "settings" / "service.env"
        environment.parent.mkdir()
        environment.write_text("REGION=initial\n")
        model["services"]["delivery-indexer"]["env_file"] = ["settings/service.env"]
        compose.write_text(json.dumps(model))
        process = self.supervise("--max-restarts", "1")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        self.wait_for(self.capture_state, lambda state: len(state["modules"]) == 2 and all(
            item.get("dockerCursor") for item in state["modules"].values()))
        os.kill(first["childPid"], signal.SIGKILL)
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        environment.write_text("REGION=changed\n")
        self.assert_retry_refuses_configuration_drift(process)

    def test_retry_refuses_docker_current_context_switch_with_same_compose_model(self):
        first_host = "unix://" + str(self.fixture / "runtime-a.sock")
        other_host = "unix://" + str(self.fixture / "old setup" / "runtime-b.sock")
        self.docker_context("desktop-instance", first_host)
        self.docker_context("isolated-build", other_host)
        self.select_current_docker_context("desktop-instance")
        compose = (self.config_dir / "compose.json").read_bytes()
        process = self.supervise("--max-restarts", "1")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        os.kill(first["childPid"], signal.SIGKILL)
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        self.select_current_docker_context("isolated-build")

        stderr = self.assert_retry_refuses_configuration_drift(process)
        self.assert_docker_reads_use_host(first_host)
        self.assertEqual(compose, (self.config_dir / "compose.json").read_bytes())
        public = self.status.read_text() + stderr + json.dumps(self.collection_status())
        for host in (first_host, other_host):
            self.assertNotIn(host.removeprefix("unix://"), public)

    def test_running_attempt_keeps_bound_socket_when_selected_context_is_edited(self):
        original = "unix://" + str(self.fixture / "primary.sock")
        changed = "unix://" + str(self.fixture / "nested" / "secondary.sock")
        name = "selected-worker"
        self.env["DOCKER_CONTEXT"] = name
        self.docker_context(name, original)
        process = self.supervise("--max-restarts", "1")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        initial = self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        self.docker_context(name, changed)
        self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor")
                      != initial["modules"][self.module]["dockerCursor"])
        self.assert_docker_reads_use_host(original)
        os.kill(first["childPid"], signal.SIGKILL)
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        self.assert_retry_refuses_configuration_drift(process)

    def test_child_rechecks_docker_endpoint_after_initial_validation(self):
        name = "initial-selection"
        original = "unix://" + str(self.fixture / "before-init.sock")
        changed = "unix://" + str(self.fixture / "after-init.sock")
        path = self.docker_context(name, original)
        self.select_current_docker_context(name)
        (self.fixture / "replace-docker-context-during-init").write_text(
            json.dumps([str(path), self.docker_context_metadata(name, changed)]))

        refused = self.run_command(SUPERVISOR, "--output", str(self.output), "--max-restarts", "1")
        self.assertEqual(1, refused.returncode, refused.stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 1),
                         (failure["status"], failure["reason"], failure["attempt"]))
        self.assertFalse((self.fixture / "compose-reads").exists())
        self.assertFalse((self.fixture / "reads").exists())
        self.assertEqual("UNAVAILABLE", self.collection_status()["status"])

    def test_unresolved_local_docker_endpoint_refuses_launch(self):
        name = "synthetic-endpoint"
        self.env["DOCKER_CONTEXT"] = name
        for host in (None, "unix://relative.sock", "tcp://127.0.0.1:2375"):
            with self.subTest(host=host):
                self.docker_context(name, host)
                refused = self.run_command(SUPERVISOR, "--output", str(self.output), "--max-restarts", "0")
                self.assertEqual(1, refused.returncode, refused.stderr)
                failure = json.loads(self.status.read_text())
                self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_UNAVAILABLE", 0),
                                 (failure["status"], failure["reason"], failure["attempt"]))
                self.assertFalse((self.fixture / "starts").exists())
                self.assertFalse((self.fixture / "reads").exists())
                self.assertEqual("UNAVAILABLE", self.collection_status()["status"])

    def test_failed_container_lookup_redacts_the_bound_socket(self):
        host = "unix://" + str(self.fixture / "unavailable-engine.sock")
        self.env["DOCKER_HOST"] = host
        (self.fixture / "reject-compose-ps").touch()
        process = self.supervise("--max-restarts", "0")
        state = self.wait_for(self.capture_state, lambda state: (
            state["modules"].get(self.module, {}).get("lastStatus") == "FAILED"))
        self.assertEqual("DOCKER_CONTAINER_LOOKUP_FAILED", state["modules"][self.module]["lastReason"])
        result = self.collection_status()
        self.assertEqual("FAILED", result["status"])
        self.assertIsNone(result["modules"][0]["lastConfirmedDockerUntil"])
        self.assertNotIn(host.removeprefix("unix://"), self.capture_state.read_text() + json.dumps(result))
        self.assertFalse((self.fixture / "reads").exists())
        self.stop(process, signal.SIGTERM)

    def assert_retry_refuses_configuration_drift(self, process):
        checkpoint = self.capture_state.read_bytes()
        raw = {path: path.read_bytes() for path in self.output.glob("*.jsonl")}
        self.assertTrue(raw)
        before = self.collection_status()
        failure = self.wait_for(self.status, lambda state: state["status"] == "FAILED" or state["attempt"] > 1)
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 1),
                         (failure["status"], failure["reason"], failure["attempt"]))
        _, stderr = process.communicate(timeout=5)
        self.assertEqual(1, process.returncode, stderr)
        self.assertEqual(1, len((self.fixture / "starts").read_text().splitlines()))
        self.assertEqual(checkpoint, self.capture_state.read_bytes())
        self.assertEqual(raw, {path: path.read_bytes() for path in self.output.glob("*.jsonl")})
        after = self.collection_status()
        for status in (before, after):
            self.assertEqual("RECENT", status["status"])
            self.assertTrue(all(module["coverage"] == "PARTIAL" for module in status["modules"]))
        self.assertEqual({item["module"]: item["lastConfirmedDockerUntil"] for item in before["modules"]},
                         {item["module"]: item["lastConfirmedDockerUntil"] for item in after["modules"]})
        return stderr

    def test_missing_telemetry_configuration_refuses_launch(self):
        (self.config_dir / "telemetry.json").unlink()
        refused = self.run_command(SUPERVISOR, "--output", str(self.output))
        self.assertEqual(1, refused.returncode, refused.stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_UNAVAILABLE", 0),
                         (failure["status"], failure["reason"], failure["attempt"]))
        self.assertFalse((self.fixture / "starts").exists())
        self.assertEqual("UNAVAILABLE", self.collection_status()["status"])

    def test_missing_compose_service_environment_refuses_launch(self):
        compose = self.config_dir / "compose.json"
        model = json.loads(compose.read_text())
        model["services"][self.module]["env_file"] = ["missing/settings.env"]
        compose.write_text(json.dumps(model))
        refused = self.run_command(SUPERVISOR, "--output", str(self.output))
        self.assertEqual(1, refused.returncode, refused.stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_UNAVAILABLE", 0),
                         (failure["status"], failure["reason"], failure["attempt"]))
        self.assertFalse((self.fixture / "starts").exists())
        self.assertEqual("UNAVAILABLE", self.collection_status()["status"])

    def test_child_checks_configuration_again_before_starting_docker(self):
        (self.fixture / "replace-compose-during-init").write_text(str(self.config_dir / "compose.json"))
        refused = self.run_command(SUPERVISOR, "--output", str(self.output), "--max-restarts", "1")
        self.assertEqual(1, refused.returncode, refused.stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 1),
                         (failure["status"], failure["reason"], failure["attempt"]))
        self.assertIn("CAPTURE_CONFIGURATION_CHANGED", refused.stderr)
        self.assertFalse((self.fixture / "compose-reads").exists())
        self.assertEqual("UNAVAILABLE", self.collection_status()["status"])

    def test_child_checks_dotenv_again_before_reading_logs(self):
        dotenv = self.config_dir / ".env"
        dotenv.write_text("COMPOSE_PROJECT_NAME=launch-stack\n")
        (self.fixture / "replace-dotenv-during-init").write_text(str(dotenv))
        refused = self.run_command(SUPERVISOR, "--output", str(self.output), "--max-restarts", "1")
        self.assertEqual(1, refused.returncode, refused.stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", "CAPTURE_CONFIGURATION_CHANGED", 1),
                         (failure["status"], failure["reason"], failure["attempt"]))
        self.assertFalse((self.fixture / "reads").exists())
        self.assertEqual("UNAVAILABLE", self.collection_status()["status"])

    def test_clean_child_exit_does_not_restart_or_invent_evidence(self):
        (self.fixture / "clean-exit").touch()
        result = self.run_command(SUPERVISOR, "--output", str(self.output))
        self.assertEqual(0, result.returncode, result.stderr)
        status = json.loads(self.status.read_text())
        self.assertEqual(("STOPPED", "CHILD_EXITED_NORMALLY", 1, 0),
                         (status["status"], status["reason"], status["attempt"], status["lastExitCode"]))
        self.assertEqual("UNAVAILABLE", self.collection_status()["status"])

    def test_restarts_owned_capture_and_resumes_cursor_with_same_options(self):
        second = "checkout-projector"
        self.configure(self.fixture / "source" / "release 7", [self.module, second])
        self.docker_context("ambient-docker", "unix://" + str(self.fixture / "ambient.sock"))
        self.select_current_docker_context("ambient-docker")
        host = "unix://" + str(self.fixture / "capture-override.sock")
        self.env["DOCKER_HOST"] = host
        process = self.supervise("--max-restarts", "1", "--retained-bytes", "131072",
                                 "--docker-window-seconds", "900", "--docker-log-timeout-seconds", "7")
        first = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        self.wait_for(self.capture_state, lambda state: len(state["modules"]) == 2 and all(
            item.get("dockerCursor") for item in state["modules"].values()))
        first_status = self.collection_status()
        self.assertEqual("RECENT", first_status["status"])
        raw = {path: path.read_bytes() for path in self.output.glob("*.jsonl")}
        self.assertEqual(2, len(raw))

        os.kill(first["childPid"], signal.SIGKILL)
        waiting = self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        self.assertEqual(-signal.SIGKILL, waiting["lastExitCode"])
        self.docker_context("ambient-docker", "unix://" + str(self.fixture / "new-ambient.sock"))
        checkpoint = json.loads(self.capture_state.read_text())
        baseline = {name: item["dockerCursor"] for name, item in checkpoint["modules"].items()}
        with (self.output / "capture.lock").open("a") as probe:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

        replacement = self.wait_for(self.status, lambda state: state["status"] == "RUNNING" and state["attempt"] == 2)
        self.assertNotEqual(first["childPid"], replacement["childPid"])
        current = self.wait_for(self.capture_state, lambda state: all(
            datetime.datetime.fromisoformat(state["modules"][name]["dockerCursor"])
            > datetime.datetime.fromisoformat(cursor) for name, cursor in baseline.items()))
        for name in baseline:
            item = current["modules"][name]
            self.assertEqual(131072, item["retention"]["limitBytes"])
            self.assertEqual(900, item["dockerRead"]["maximumWindowSeconds"])
            self.assertEqual(7, item["dockerRead"]["readTimeoutSeconds"])
        calls = [json.loads(line) for line in (self.fixture / "reads").read_text().splitlines()]
        for name, cursor in baseline.items():
            read = next(call["args"] for call in calls if call["pid"] == replacement["childPid"]
                        and call["args"][-1] == "original-stack-container-" + name)
            self.assertEqual(cursor, read[read.index("--since") + 1])
        self.assertEqual(2, self.stop(process, signal.SIGTERM)["attempt"])
        self.assert_docker_reads_use_host(host)
        self.assertEqual(raw, {path: path.read_bytes() for path in self.output.glob("*.jsonl")})
        with self.assertRaises(ProcessLookupError):
            os.kill(replacement["childPid"], 0)

    def test_exclusive_ownership_with_standalone_capture_and_output_alias(self):
        legacy = self.launch(COLLECTOR, "watch", "--output", str(self.output))
        self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        refused = self.run_command(SUPERVISOR, "--output", str(self.output))
        self.assertEqual(1, refused.returncode)
        self.assertIn("CAPTURE_ALREADY_RUNNING", refused.stderr)
        self.assertFalse(self.status.exists())
        self.assertIsNone(legacy.poll())
        legacy.terminate()
        legacy.communicate(timeout=10)

        supervisor = self.supervise()
        owner = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        alias = self.fixture / "same-output"
        alias.symlink_to(self.output, target_is_directory=True)
        for arguments in [(SUPERVISOR,), (COLLECTOR, "poll")]:
            duplicate = self.run_command(*arguments, "--output", str(alias))
            self.assertEqual(1, duplicate.returncode)
            self.assertIn("CAPTURE_ALREADY_RUNNING", duplicate.stderr)
        self.assertEqual(owner, json.loads(self.status.read_text()))
        self.assertEqual(1, self.stop(supervisor, signal.SIGINT)["attempt"])

    def test_restart_exhaustion_preserves_raw_state_and_failed_consumer_result(self):
        process = self.supervise("--max-restarts", "2")
        owner = self.wait_for(self.status, lambda state: state["status"] == "RUNNING")
        self.wait_for(self.capture_state, lambda state: state["modules"][self.module].get("dockerCursor"))
        cursor = self.collection_status()["modules"][0]["lastConfirmedDockerUntil"]
        self.assertIsNotNone(cursor)
        raw = {path: path.read_bytes() for path in self.output.glob("*.jsonl")}
        self.assertTrue(raw)
        (self.fixture / "reject-logs").touch()
        failed_capture = self.wait_for(self.capture_state, lambda state: (
            state["modules"].get(self.module, {}).get("lastStatus") == "FAILED"))
        self.assertEqual("DOCKER_LOG_FAILED", failed_capture["modules"][self.module]["lastReason"])
        (self.fixture / "reject-init").touch()
        os.kill(owner["childPid"], signal.SIGTERM)
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        capture = self.capture_state.read_bytes()

        _, stderr = process.communicate(timeout=10)
        self.assertEqual(1, process.returncode, stderr)
        self.assertIn("RESTART_LIMIT_EXHAUSTED", stderr)
        failure = json.loads(self.status.read_text())
        self.assertEqual(("FAILED", 3, 1, "CHILD_EXITED", None),
                         (failure["status"], failure["attempt"], failure["lastExitCode"],
                          failure["lastFailure"], failure["childPid"]))
        starts = (self.fixture / "starts").read_text().splitlines()
        self.assertEqual(3, len(starts))
        self.assertEqual(3, len(set(starts)))
        self.assertEqual(str(owner["childPid"]), starts[0])
        self.assertEqual(capture, self.capture_state.read_bytes())
        self.assertEqual(raw, {path: path.read_bytes() for path in self.output.glob("*.jsonl")})
        result = self.collection_status()
        self.assertEqual("FAILED", result["status"])
        self.assertEqual("UNCLASSIFIED_FAILURE", result["modules"][0]["failureReason"])
        self.assertIn("COLLECTION_ATTEMPT_FAILED", result["modules"][0]["reasons"])
        self.assertEqual(cursor, result["modules"][0]["lastConfirmedDockerUntil"])

    def test_stop_during_retry_and_empty_input_are_not_collection_success(self):
        self.configure(self.fixture / "empty configuration", [])
        process = self.supervise()
        self.wait_for(self.status, lambda state: state["status"] == "RESTART_WAIT")
        self.assertEqual(1, self.stop(process, signal.SIGINT)["attempt"])
        self.assertEqual(1, len((self.fixture / "starts").read_text().splitlines()))
        self.assertFalse(self.capture_state.exists())
        self.assertEqual("UNAVAILABLE", self.collection_status()["status"])
        refused = self.run_command(SUPERVISOR, "--output", str(self.output), "--max-restarts", "0")
        self.assertEqual(1, refused.returncode)
        self.assertIn("CAPTURE_PAGES_INVALID", refused.stderr)
        self.assertEqual("FAILED", json.loads(self.status.read_text())["status"])

    def test_unrelated_inherited_descriptor_cannot_stand_in_for_capture_lock(self):
        (self.output / "capture.lock").touch()
        with (self.output / "integration.json").open("rb") as other:
            refused = self.run_command(COLLECTOR, "poll", "--output", str(self.output),
                                       env=dict(self.env, JJAMTONG_CAPTURE_LOCK_FD=str(other.fileno())),
                                       pass_fds=(other.fileno(),))
        self.assertEqual(1, refused.returncode)
        self.assertIn("CAPTURE_LOCK_HANDOFF_INVALID", refused.stderr)
        self.assertFalse(self.capture_state.exists())


if __name__ == "__main__":
    unittest.main()
