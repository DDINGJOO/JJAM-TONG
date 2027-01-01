"""Run a trusted, instrumented Java probe twice in a private local workspace."""
import argparse
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import zipfile
import zlib

from jjamtong.apps.web.first_request_report import MARKER, render
from jjamtong.tools.service_analysis.catalog import CatalogSnapshot, ServiceRepositoryReader, _MAX_BYTES
from jjamtong.tools.service_analysis.session_binding import compare_session_binding


# Match the Rust SDK limits so the handler can write before HTTP headers are read.
MAX_NATIVE_SPANS = 8
FUNCTION_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)*")


class Stop(Exception):
    def __init__(self, status, reason):
        self.result = {"status": status, "reason": reason}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Stop("UNKNOWN", "arguments")


def local(name, suffix):
    if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", name) or not name.endswith(suffix):
        raise Stop("RESTRICTED", "workspace")
    path = Path(name)
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise Stop("RESTRICTED", "file-type")
    except FileNotFoundError:
        if suffix != ".html":
            raise Stop("UNKNOWN", "missing-file") from None
    return path


def read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Stop("PARTIAL", "input-limit")
    return data


def unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise Stop("UNKNOWN", "ambiguous-approval")
    return dict(pairs)


def registration(path, selection):
    fields = {"tenantId", "snapshotId", "sha256", "serviceId"}
    if (not path or type(selection) is not dict or set(selection) != fields
            or not all(isinstance(v, str) and v for v in selection.values())):
        raise Stop("UNKNOWN", "registration")
    snapshot = CatalogSnapshot(read(local(path, ".json"), _MAX_BYTES), selection["snapshotId"],
                               selection["sha256"], selection["tenantId"])
    query = ServiceRepositoryReader(snapshot).repositories_for_service(selection["serviceId"], limit=1)
    if query["status"]["state"] == "AUTHORIZATION_RESTRICTED":
        raise Stop("RESTRICTED", "catalog")
    if query["status"]["state"] != "AVAILABLE" or len(query["items"]) != 1:
        raise Stop("UNKNOWN", "registration")
    link = query["items"][0]
    version = link["provenance"]["version"]
    if (link["trust"] != "DECLARED" or link["role"] != "source"
            or not isinstance(version, dict) or not version.get("revision")
            or not version.get("modulePath") or version["modulePath"] != link["pathScope"]):
        raise Stop("UNKNOWN", "source")
    return dict(selection, repositoryId=link["repositoryId"], revision=version["revision"],
                modulePath=version["modulePath"])


def approved(args):
    if not args.approval or not args.sha256 or not args.jar:
        raise Stop("UNKNOWN", "approval-missing")
    raw = read(local(args.approval, ".json"), 8192)
    if hashlib.sha256(raw).hexdigest() != args.sha256:
        raise Stop("MISMATCH", "approval")
    record = json.loads(raw.decode(), object_pairs_hook=unique)
    if not isinstance(record, dict):
        raise Stop("UNKNOWN", "approval")
    if record.get("format") != "java-http-pair-v1":
        raise Stop("UNSUPPORTED", "capture-format")
    library = None
    if "native" in record or args.native_library is not None:
        native = record.pop("native", None)
        if (not isinstance(native, dict) or set(native) not in (
                {"sha256", "symbol"}, {"sha256", "symbol", "functions"})
                or not isinstance(native["sha256"], str) or not isinstance(native["symbol"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", native["sha256"])
                or not re.fullmatch(r"Java_[A-Za-z0-9_]{1,251}", native["symbol"])
                or not args.native_library):
            raise Stop("UNKNOWN", "native-approval")
        if "functions" in native:
            functions = native["functions"]
            if (not isinstance(functions, list) or not 1 <= len(functions) <= MAX_NATIVE_SPANS
                    or not all(isinstance(name, str) and len(name) <= 64 and FUNCTION_NAME.fullmatch(name)
                               for name in functions)
                    or len(set(functions)) != len(functions)):
                raise Stop("UNKNOWN", "native-functions-approval")
        suffix = {"darwin": ".dylib", "linux": ".so"}.get(sys.platform)
        if not suffix:
            raise Stop("UNSUPPORTED", "native-platform")
        library = read(local(args.native_library, suffix), 32 * 1024 * 1024)
        if hashlib.sha256(library).hexdigest() != native["sha256"]:
            raise Stop("MISMATCH", "native-build")
    linked = "registration" in record or args.snapshot is not None
    selection = record.pop("registration", None)
    fields = {"format", "buildId", "buildFingerprint", "handler", "route"}
    if set(record) != fields or any(type(v) is not str or not v for v in record.values()):
        raise Stop("UNKNOWN", "approval-fields")
    if not (re.fullmatch(r"[A-Za-z0-9_.:+/-]{1,128}", record["buildId"])
            and re.fullmatch(r"[0-9a-f]{64}", record["buildFingerprint"])
            and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_.$]{0,255}", record["handler"])
            and re.fullmatch(r"/[A-Za-z0-9_/-]{0,127}", record["route"])):
        raise Stop("UNSUPPORTED", "capture-config")
    if linked:
        record["registration"] = registration(args.snapshot, selection)
    jar = read(local(args.jar, ".jar"), 32 * 1024 * 1024)
    if hashlib.sha256(jar).hexdigest() != record["buildFingerprint"]:
        raise Stop("MISMATCH", "build")
    try:
        with zipfile.ZipFile(io.BytesIO(jar)) as archive:
            names = archive.namelist()
            for name in ("META-INF/MANIFEST.MF", record["handler"].replace(".", "/") + ".class",
                         "io/jjamtong/requestcapture/RequestCapture.class"):
                if names.count(name) != 1:
                    raise Stop("UNSUPPORTED", "load-source")
            with archive.open("META-INF/MANIFEST.MF") as stream:
                manifest = stream.read(65537)
            if len(manifest) > 65536 or re.search(
                    rb"(?:^|[\r\n])(?:class-path|launcher-agent-class):", manifest, re.I):
                raise Stop("UNSUPPORTED", "load-source")
    except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError):
        raise Stop("UNSUPPORTED", "jar") from None
    if library is not None:
        record["native"] = native
    return record, jar, library


def frame(pipe, tag, length):
    data = pipe.readline(1025)
    if len(data) > 1024 or not data.endswith(b"\n") or data.strip() == b"PARTIAL":
        raise Stop("PARTIAL", "incomplete-channel")
    if data.strip() == b"LISTENER_UNAVAILABLE":
        raise Stop("PARTIAL", "loopback-unavailable")
    if data.strip() == b"FUNCTIONS_PARTIAL":
        raise Stop("PARTIAL", "native-functions-incomplete")
    if data.strip() == b"NATIVE_REQUIRED":
        raise Stop("UNKNOWN", "native-approval")
    if data.strip() == b"UNSUPPORTED":
        raise Stop("UNSUPPORTED", "load-source")
    try:
        parts = data.decode("ascii").rstrip("\r\n").split("\t")
    except UnicodeDecodeError:
        raise Stop("UNKNOWN", "channel-fields") from None
    if len(parts) != length or parts[0] != tag or not all(field.strip() for field in parts):
        raise Stop("UNKNOWN", "channel-fields")
    return parts[1:]


def native_functions(pipe, session, request, allowed, duration):
    sid, rid, count, payload = frame(pipe, "FUNCTIONS", 5)
    if (sid, rid) != (session, request):
        raise Stop("MISMATCH", "native-functions-binding")
    if not re.fullmatch(r"[0-9]{1,2}", count):
        raise Stop("UNKNOWN", "native-functions-count")
    rows = payload.split(";")
    if not 1 <= int(count) <= MAX_NATIVE_SPANS or len(rows) != int(count):
        raise Stop("PARTIAL", "native-functions-count")

    spans = []
    # Stack entries hold a span ID and its inclusive timing bounds within Rust.
    stack = [(0, 0, duration)]
    for index, row in enumerate(rows, 1):
        match = re.fullmatch(r"([0-9]),([0-9]),([0-9]{1,12}),([0-9]{1,12}),([^,]+)", row)
        if not match:
            raise Stop("UNKNOWN", "native-functions-fields")
        span_id, parent, offset, elapsed = map(int, match.groups()[:4])
        name = match[5]
        if span_id != index:
            raise Stop("MISMATCH", "native-functions-order")
        if name not in allowed:
            raise Stop("MISMATCH", "native-functions-name")
        earliest = 0
        while len(stack) > 1 and stack[-1][0] != parent:
            _, _, earliest = stack.pop()
        active, start, end = stack[-1]
        if parent != active:
            raise Stop("MISMATCH", "native-functions-parent")
        if offset < max(start, earliest) or offset + elapsed > end:
            raise Stop("MISMATCH", "native-functions-timing")
        spans.append(dict(spanId=span_id, parentSpanId=parent, function=name,
                          offsetNs=offset, durationNs=elapsed))
        stack.append((span_id, offset, offset + elapsed))
    return spans


def observe(proc, record, session, request_ids):
    pipe = proc.stdout
    native = record.get("native")
    if native and frame(pipe, "LOADED", 2) != [native["sha256"]]:
        raise Stop("MISMATCH", "native-load")
    sid, digest, handler, port = frame(pipe, "READY", 5)
    if (sid, digest, handler) != (session, record["buildFingerprint"], record["handler"]):
        raise Stop("MISMATCH", "loaded-handler")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise Stop("UNKNOWN", "listener")
    spans = []
    for request in request_ids:
        client = http.client.HTTPConnection("127.0.0.1", int(port), timeout=4)
        try:
            client.request("GET", record["route"], headers={
                "X-Request-Id": request, "X-Probe-Session": session})
            with client.getresponse() as response:
                echoed = response.getheader("X-Request-Id")
                if not echoed or not echoed.strip():
                    raise Stop("UNKNOWN", "response-id")
                if echoed != request:
                    raise Stop("MISMATCH", "response-id")
                status = response.status
        finally:
            client.close()
        if native:
            if frame(pipe, "JNI", 2) != [request]:
                raise Stop("MISMATCH", "native-parent")
            rust_session, rust_id, symbol, nanos = frame(pipe, "RUST", 5)
            if (rust_session, rust_id, symbol) != (session, request, native["symbol"]):
                raise Stop("MISMATCH", "native-binding")
            if not re.fullmatch(r"[0-9]{1,12}", nanos):
                raise Stop("UNKNOWN", "native-timing")
            rust = dict(sha256=native["sha256"], symbol=symbol, durationNs=int(nanos), origin="dladdr")
            if "functions" in native:
                rust["spans"] = native_functions(pipe, session, request, native["functions"], rust["durationNs"])
        sid, digest, observed, code, duration, offset, child = frame(pipe, "SPAN", 8)
        expected = dict(sessionId=session, buildFingerprint=record["buildFingerprint"], requestId=request)
        binding = compare_session_binding(approved=expected, observed=dict(
            sessionId=sid, buildFingerprint=digest, requestId=observed))
        if binding["status"] != "match" or str(status) != code or status not in (204, 500):
            raise Stop("MISMATCH", "request-binding")
        if not all(re.fullmatch(r"[0-9]{1,12}", n) for n in (duration, offset, child)):
            raise Stop("UNKNOWN", "timing")
        if int(offset) + int(child) > int(duration):
            raise Stop("MISMATCH", "child-timing")
        spans.append(dict(**expected, httpStatus=status, durationNs=int(duration),
                          childOffsetNs=int(offset), childDurationNs=int(child)))
        if native:
            if rust["durationNs"] > int(child):
                raise Stop("MISMATCH", "native-timing")
            spans[-1]["native"] = rust
    if pipe.read(1):
        raise Stop("MISMATCH", "extra-record")
    if proc.wait(timeout=2):
        raise Stop("PARTIAL", "child-exit")
    return spans


def launch(args):
    record, jar, library = approved(args)
    home = os.environ.get("JAVA_HOME")
    if not home or not Path(home).is_absolute():
        raise Stop("RESTRICTED", "java-home")
    java = Path(home) / "bin" / ("java.exe" if os.name == "nt" else "java")
    if not java.is_file():
        raise Stop("RESTRICTED", "java-home")
    session = secrets.token_hex(16)
    ids = [secrets.token_hex(16), secrets.token_hex(16)]
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    env.update(JJAM_SESSION=session, JJAM_ROUTE=record["route"])
    with tempfile.TemporaryDirectory(dir=".") as temp:
        (Path(temp) / "run.jar").write_bytes(jar)
        if library is not None:
            staged = Path(temp) / "probe.native"
            staged.write_bytes(library)
            env["JJAM_NATIVE"] = record["native"]["sha256"]
            if "functions" in record["native"]:
                env["JJAM_NATIVE_FUNCTIONS"] = ",".join(record["native"]["functions"])
        with subprocess.Popen([java, "-Xmx128m", "-jar", "run.jar"], cwd=temp, env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            watchdog = threading.Timer(15, proc.kill)
            watchdog.start()
            try:
                spans = observe(proc, record, session, ids)
            finally:
                watchdog.cancel()
                if proc.poll() is None:
                    proc.kill()
                watchdog.join()
        if library is not None and read(staged, len(library)) != library:
            raise Stop("MISMATCH", "native-changed")
    return {**record, **spans[args.select - 1], "status": "MATCHED", "selected": args.select,
            "source": "child-stdout", "approvalSha256": args.sha256}


def publish(path, result):
    tmp = tempfile.NamedTemporaryFile(dir=".", delete=False)
    pending = Path(tmp.name)
    try:
        with tmp:
            tmp.write(render(result).encode())
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def main(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--report", required=True, help="Dedicated report filename in the private working directory")
    parser.add_argument("--jar")
    parser.add_argument("--native-library")
    parser.add_argument("--snapshot")
    parser.add_argument("--approval")
    parser.add_argument("--sha256")
    parser.add_argument("--select", default="1")
    try:
        output = Parser(add_help=False, allow_abbrev=False)
        output.add_argument("--report", action="append")
        names = output.parse_known_args(argv)[0].report
        if not names or "-h" in argv or "--help" in argv:
            parser.parse_args(argv)
            raise Stop("UNKNOWN", "report")
        if len(set(names)) != 1:
            raise Stop("UNKNOWN", "ambiguous-report")
        path = local(names[0], ".html")
        if path.exists():
            with path.open("rb") as current:
                if current.read(len(MARKER)) != MARKER.encode():
                    raise Stop("RESTRICTED", "unmanaged-report")
        publish(path, dict(status="PARTIAL", reason="unfinished"))
        selected = None
        try:
            args = parser.parse_args(argv)
            if args.select not in ("1", "2"):
                raise Stop("UNKNOWN", "selection")
            args.select = int(args.select)
            if args.native_library:
                selected = args.select
            result = launch(args)
        except Stop as failure:
            result = failure.result
        except (ValueError, RecursionError):
            result = dict(status="UNKNOWN", reason="invalid-input")
        except PermissionError:
            result = dict(status="RESTRICTED", reason="access")
        except (OSError, http.client.HTTPException, subprocess.SubprocessError, KeyboardInterrupt):
            result = dict(status="PARTIAL", reason="interrupted")
        if selected is not None and result["status"] != "MATCHED":
            result["selected"] = selected
        publish(path, result)
    except Stop as failure:
        result = failure.result
    except OSError:
        result = dict(status="RESTRICTED", reason="report")
    print(json.dumps(result))
    return 0 if result["status"] == "MATCHED" else 1
