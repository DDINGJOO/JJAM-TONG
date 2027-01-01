"""Compare two instrumented Java-to-Rust HTTP requests on loopback."""
from contextlib import ExitStack, contextmanager
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib

from jjamtong.apps.web.distributed_report import MARKER, render
from jjamtong.collectors.trace_ingest.first_request import Parser, Stop, local, read, unique


FORMAT = "distributed-http-v1"
FILE_LIMIT = 32 * 1024 * 1024
RUN_SECONDS = 20
FRAME_LIMIT = 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def approved(args):
    approval = read(local(args.approval, ".json"), 8192)
    if digest(approval) != args.sha256:
        raise Stop("MISMATCH", "approval-digest")
    config = json.loads(approval.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(config, dict) or config.get("format") != FORMAT:
        raise Stop("UNSUPPORTED", "approval-format")
    if set(config) != {"format", "java", "rust"}:
        raise Stop("UNKNOWN", "approval-fields")
    for build in (config["java"], config["rust"]):
        if (not isinstance(build, dict) or set(build) != {"buildId", "sha256", "route"}
                or not matches(build["buildId"], r"[A-Za-z0-9_.:+/-]{1,128}")
                or not matches(build["sha256"], r"[0-9a-f]{64}")
                or not matches(build["route"], r"/[A-Za-z0-9_/-]{0,127}")
                or "//" in build["route"]):
            raise Stop("UNKNOWN", "approval-fields")

    jar = read(local(args.jar, ".jar"), FILE_LIMIT)
    binary = read(local(args.rust, ""), FILE_LIMIT)
    if digest(jar) != config["java"]["sha256"]:
        raise Stop("MISMATCH", "java-build")
    if digest(binary) != config["rust"]["sha256"]:
        raise Stop("MISMATCH", "rust-build")
    try:
        with zipfile.ZipFile(io.BytesIO(jar)) as archive:
            name = "META-INF/MANIFEST.MF"
            if [entry for entry in archive.namelist() if entry.upper() == name] != [name]:
                raise Stop("UNSUPPORTED", "jar-manifest")
            with archive.open(name) as stream:
                manifest = stream.read(65537)
            if len(manifest) > 65536 or re.search(
                    rb"(?:^|[\r\n])(?:class-path|launcher-agent-class):", manifest, re.I):
                raise Stop("UNSUPPORTED", "jar-manifest")
    except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError, NotImplementedError):
        raise Stop("UNSUPPORTED", "jar-manifest") from None
    return config, jar, binary


class Channel:
    """A bounded ASCII channel with an absolute deadline, including final EOF."""

    def __init__(self, stream, deadline):
        self.fd = stream.fileno()
        self.deadline = deadline
        self.pending = b""
        os.set_blocking(self.fd, False)

    def _read(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
            raise Stop("PARTIAL", "channel-timeout")
        return os.read(self.fd, FRAME_LIMIT + 1)

    def frame(self, tag, count):
        while b"\n" not in self.pending:
            if len(self.pending) >= FRAME_LIMIT:
                raise Stop("UNKNOWN", "channel-limit")
            piece = self._read()
            if not piece:
                raise Stop("PARTIAL", "missing-record")
            self.pending += piece
        line, self.pending = self.pending.split(b"\n", 1)
        if len(line) >= FRAME_LIMIT:
            raise Stop("UNKNOWN", "channel-limit")
        if line == b"LISTENER_UNAVAILABLE":
            raise Stop("PARTIAL", "loopback-unavailable")
        try:
            fields = line.decode("ascii").split("\t")
        except UnicodeDecodeError:
            raise Stop("UNKNOWN", "channel-fields") from None
        if fields[0] != tag or len(fields) != count + 1 or not all(fields):
            raise Stop("UNKNOWN", "channel-fields")
        return fields[1:]

    def finish(self):
        if self.pending or self._read():
            raise Stop("MISMATCH", "extra-record")


def ready(channel, session, binding):
    actual_session, actual_binding, port = channel.frame("READY", 3)
    if (actual_session, actual_binding) != (session, binding):
        raise Stop("MISMATCH", "process-binding")
    if not matches(port, r"[1-9][0-9]{0,4}") or int(port) > 65535:
        raise Stop("UNKNOWN", "loopback-port")
    return int(port)


def traceparent(trace, parent):
    return f"00-{trace}-{parent}-01"


def fresh_id(nbytes):
    value = secrets.token_hex(nbytes)
    while int(value, 16) == 0:
        value = secrets.token_hex(nbytes)
    return value


def exchange(port, route, session, context):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    start = time.monotonic_ns()
    try:
        client.request("GET", route, headers={
            "X-JJAM-Session": session, "traceparent": context, "Connection": "close",
        })
        with client.getresponse() as response:
            echoed = response.headers.get_all("traceparent")
            if echoed is None:
                raise Stop("PARTIAL", "response-traceparent")
            if echoed != [context]:
                raise Stop("MISMATCH", "response-traceparent")
            return response.status, time.monotonic_ns() - start
    finally:
        client.close()


def span(channel, role, session, binding, trace, parent, route, seen):
    (kind, sid, build, frame_route, actual_trace, ident, actual_parent, code,
     duration, offset) = channel.frame("SPAN", 10)
    if (kind, sid, build, frame_route, actual_trace, actual_parent) != (
            role, session, binding, route, trace, parent):
        raise Stop("MISMATCH", "span-binding")
    if not matches(ident, r"[0-9a-f]{16}") or ident == "0" * 16:
        raise Stop("UNKNOWN", "span-id")
    if ident in seen:
        raise Stop("MISMATCH", "duplicate-span")
    seen.add(ident)
    if not matches(code, r"[2-5][0-9]{2}"):
        raise Stop("UNKNOWN", "http-status")
    if not matches(duration, r"[1-9][0-9]{0,10}") or not matches(offset, r"[0-9]{1,11}"):
        raise Stop("UNKNOWN", "duration")
    if role != "java-client" and int(offset) != 0:
        raise Stop("MISMATCH", "server-offset")
    result = dict(role=role, route=route, spanId=ident, parentSpanId=parent,
                  httpStatus=int(code), durationNs=int(duration))
    if role == "java-client":
        result["offsetNs"] = int(offset)
    return result


def observe(java, rust, port, session, config, rust_binding, contexts, selected):
    java_build, rust_build = config["java"], config["rust"]
    seen = {parent for _, parent in contexts}
    result = None
    for index, (trace, ingress) in enumerate(contexts, 1):
        status, elapsed = exchange(port, java_build["route"], session, traceparent(trace, ingress))
        root = span(java, "java-server", session, java_build["sha256"], trace, ingress,
                    java_build["route"], seen)
        client = span(java, "java-client", session, java_build["sha256"], trace, root["spanId"],
                      rust_build["route"], seen)
        server = span(rust, "rust-server", session, rust_binding, trace, client["spanId"],
                      rust_build["route"], seen)
        if root["httpStatus"] != status or client["httpStatus"] != server["httpStatus"]:
            raise Stop("MISMATCH", "http-status")
        if (root["durationNs"] > elapsed
                or client["offsetNs"] + client["durationNs"] > root["durationNs"]
                or server["durationNs"] > client["durationNs"]):
            raise Stop("MISMATCH", "duration")
        if index == selected:
            result = dict(traceId=trace, httpStatus=status, spans=[root, client, server])
    java.finish()
    rust.finish()
    return result


def stage(directory, name, data, mode):
    path = directory / name
    path.write_bytes(data)
    path.chmod(mode)
    return path


def file_identity(path):
    info = path.stat()
    return f"{info.st_dev}:{info.st_ino}"


@contextmanager
def interruptible_waits():
    """Defer CLI cancellation during process registration and cleanup."""
    pending = False
    waiting = False

    def cancel(signum, frame):
        nonlocal pending
        if not pending:
            pending = True
            if waiting:
                raise KeyboardInterrupt

    @contextmanager
    def wait():
        nonlocal waiting
        try:
            waiting = True
            if pending:
                raise KeyboardInterrupt
            yield
        finally:
            waiting = False

    with ExitStack() as restore:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(sig, cancel)
                restore.callback(signal.signal, sig, previous)
        yield wait
        if pending:
            raise KeyboardInterrupt


def launch(args):
    config, jar, binary = approved(args)
    home = os.environ.get("JAVA_HOME", "")
    java = Path(home) / "bin" / "java"
    if not Path(home).is_absolute() or not java.is_file():
        raise Stop("RESTRICTED", "java-home")

    session = fresh_id(16)
    traces = [fresh_id(16), fresh_id(16)]
    parents = [fresh_id(8), fresh_id(8)]
    if len(set(traces + [session])) != 3 or len(set(parents)) != 2:
        raise Stop("PARTIAL", "identifier-collision")

    with interruptible_waits() as wait, tempfile.TemporaryDirectory(dir=".") as scratch, ExitStack() as stack:
        directory = Path(scratch).resolve()
        jar_path = stage(directory, "app.jar", jar, 0o400)
        rust_path = stage(directory, "service", binary, 0o500)
        java_file = file_identity(jar_path)
        rust_file = file_identity(rust_path)
        env = {"JJAM_SESSION": session, "JJAM_JAVA_ROUTE": config["java"]["route"],
               "JJAM_RUST_ROUTE": config["rust"]["route"]}
        deadline = time.monotonic() + RUN_SECONDS

        def start(command, extra_env):
            process = stack.enter_context(subprocess.Popen(
                command, cwd=directory, env={**env, **extra_env}, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL))
            stack.callback(process.kill)
            return process, Channel(process.stdout, deadline)

        rust_proc, rust_channel = start([rust_path], {})
        with wait():
            rust_port = ready(rust_channel, session, rust_file)
        java_proc, java_channel = start(
            [java, "-Xmx128m", "--add-modules", "jdk.httpserver", "-jar", jar_path],
            {"JJAM_RUST_PORT": str(rust_port)},
        )
        # Close both local peers if an HTTP response outlasts the pipe deadline.
        def kill_children():
            java_proc.kill()
            rust_proc.kill()

        alarm = threading.Timer(max(0, deadline - time.monotonic()), kill_children)
        alarm.start()
        try:
            with wait():
                java_port = ready(java_channel, session, config["java"]["sha256"])
                if java_port == rust_port:
                    raise Stop("MISMATCH", "listener-binding")
                result = observe(java_channel, rust_channel, java_port, session, config, rust_file,
                                 list(zip(traces, parents)), args.select)
        finally:
            alarm.cancel()
            alarm.join()
        for proc in (java_proc, rust_proc):
            if proc.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                raise Stop("PARTIAL", "child-exit")
        if (file_identity(jar_path) != java_file or file_identity(rust_path) != rust_file
                or read(jar_path, len(jar)) != jar or read(rust_path, len(binary)) != binary):
            raise Stop("MISMATCH", "staged-build-changed")

    return dict(result, status="MATCHED", format=FORMAT, selected=args.select, sessionId=session,
                approvalSha256=args.sha256, builds={key: config[key] for key in ("java", "rust")})


def publish(path, result):
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=".", delete=False) as stream:
            pending = Path(stream.name)
            stream.write(render(result).encode("utf-8"))
        os.replace(pending, path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def main(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--report", required=True, help="Dedicated HTML filename in the private cwd")
    parser.add_argument("--approval", required=True, help="Approval JSON filename")
    parser.add_argument("--sha256", required=True, help="Approved manifest SHA-256")
    parser.add_argument("--jar", required=True, help="Instrumented Java executable JAR filename")
    parser.add_argument("--rust", required=True, help="Instrumented Rust executable filename")
    parser.add_argument("--select", default="1", help="Request 1 or 2 to report")
    try:
        output = Parser(add_help=False, allow_abbrev=False)
        output.add_argument("--report", action="append")
        names = output.parse_known_args(argv)[0].report
        if not names or "-h" in argv or "--help" in argv:
            parser.parse_args(argv)
            raise Stop("UNKNOWN", "report")
        if len(set(names)) != 1:
            raise Stop("UNKNOWN", "ambiguous-report")
        if sys.platform not in ("darwin", "linux"):
            raise Stop("UNSUPPORTED", "platform")
        cwd = Path.cwd().stat()
        if cwd.st_uid != os.getuid() or cwd.st_mode & 0o077:
            raise Stop("RESTRICTED", "private-workspace")
        path = local(names[0], ".html")
        if path.exists():
            with path.open("rb") as current:
                if current.read(len(MARKER)) != MARKER.encode():
                    raise Stop("RESTRICTED", "unmanaged-report")
        publish(path, dict(status="PARTIAL", reason="unfinished"))
        try:
            args = parser.parse_args(argv)
            if args.select not in ("1", "2"):
                raise Stop("UNKNOWN", "selection")
            args.select = int(args.select)
            result = launch(args)
        except Stop as failure:
            result = failure.result
        except (ValueError, RecursionError):
            result = dict(status="UNKNOWN", reason="invalid-input")
        except PermissionError:
            result = dict(status="RESTRICTED", reason="access")
        except (OSError, http.client.HTTPException, subprocess.SubprocessError, KeyboardInterrupt):
            result = dict(status="PARTIAL", reason="interrupted")
        publish(path, result)
    except Stop as failure:
        result = failure.result
    except OSError:
        result = dict(status="RESTRICTED", reason="report")
    print(json.dumps(result))
    return 0 if result["status"] == "MATCHED" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
