from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from jjamtong.apps.web.distributed_report import MARKER, render
from jjamtong.collectors.trace_ingest import distributed


ROOT = Path(__file__).resolve().parents[1]
SESSION = "a" * 32
JAVA = {"sha256": "b" * 64, "route": "/front/check", "buildId": "gateway-v1"}
RUST = {"sha256": "c" * 64, "route": "/worker", "buildId": "worker-v4"}
CONFIG = {"java": JAVA, "rust": RUST}
RUST_FILE = "42:200"
CONTEXTS = [("d" * 32, "1" * 16), ("e" * 32, "2" * 16)]


def records():
    java, rust = [], []
    for (trace, ingress), ids, status in zip(CONTEXTS, ("345", "678"), (204, 503)):
        root, client, server = [digit * 16 for digit in ids]
        java.append(["java-server", SESSION, JAVA["sha256"], JAVA["route"], trace, root,
                     ingress, str(status), "100", "0"])
        java.append(["java-client", SESSION, JAVA["sha256"], RUST["route"], trace, client,
                     root, str(status), "60", "20"])
        rust.append(["rust-server", SESSION, RUST_FILE, RUST["route"], trace, server,
                     client, str(status), "40", "0"])
    return java, rust


def serialize(rows):
    return "".join("SPAN\t" + "\t".join(row) + "\n" for row in rows).encode("ascii")


@contextmanager
def pipe(data=None, delay=1):
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as stream, os.fdopen(writer, "wb") as sink:
        if data is not None:
            sink.write(data)
            sink.close()
        yield distributed.Channel(stream, time.monotonic() + delay)


class ChannelContractTests(unittest.TestCase):
    def observe(self, java, rust, select=2):
        with pipe(java) as java_channel, pipe(rust) as rust_channel, \
                patch.object(distributed, "exchange", side_effect=[(204, 120), (503, 120)]) as http:
            result = distributed.observe(java_channel, rust_channel, 51382, SESSION, CONFIG,
                                         RUST_FILE, CONTEXTS, select)
            self.assertEqual(
                [call.args for call in http.call_args_list],
                [(51382, JAVA["route"], SESSION, distributed.traceparent(*context))
                 for context in CONTEXTS],
            )
            return result

    def test_two_requests_and_only_selected_evidence(self):
        java, rust = records()
        matched = self.observe(serialize(java), serialize(rust))
        self.assertEqual((matched["traceId"], matched["httpStatus"]), ("e" * 32, 503))
        self.assertEqual([span["role"] for span in matched["spans"]],
                         ["java-server", "java-client", "rust-server"])
        self.assertNotIn("d" * 32, json.dumps(matched))
        first = self.observe(serialize(java), serialize(rust), select=1)
        self.assertEqual((first["traceId"], first["httpStatus"]), ("d" * 32, 204))
        self.assertNotIn("e" * 32, json.dumps(first))
        report = render(dict(matched, status="MATCHED", selected=2, sessionId=SESSION,
                             builds={"java": dict(JAVA, buildId="<img>"), "rust": RUST},
                             approvalSha256="f" * 64))
        self.assertIn("실행 근거 일치", report)
        self.assertIn("HTTP 오류 응답", report)
        self.assertIn("&lt;img&gt;", report)
        self.assertNotIn("<img>", report)
        self.assertNotIn("d" * 32, report)
        self.assertNotIn("204", report)
        self.assertEqual(report.count("<summary>"), 4)

    def test_reject_misattribution_on_either_channel_even_if_request_is_not_selected(self):
        cases = [
            ("other session", 1, "f" * 32, "MISMATCH", "span-binding"),
            ("other build", 2, "3:1", "MISMATCH", "span-binding"),
            ("other route", 3, "/different", "MISMATCH", "span-binding"),
            ("other request", 4, CONTEXTS[0][0], "MISMATCH", "span-binding"),
            ("duplicate", 5, "5" * 16, "MISMATCH", "duplicate-span"),
            ("zero identifier", 5, "0" * 16, "UNKNOWN", "span-id"),
            ("uppercase identifier", 5, "A" * 16, "UNKNOWN", "span-id"),
            ("other parent", 6, "4" * 16, "MISMATCH", "span-binding"),
            ("other status", 7, "204", "MISMATCH", "http-status"),
            ("impossible duration", 8, "61", "MISMATCH", "duration"),
            ("zero duration", 8, "0", "UNKNOWN", "duration"),
        ]
        for label, field, value, status, reason in cases:
            with self.subTest(label):
                java, rust = records()
                rust[1][field] = value
                with self.assertRaises(distributed.Stop) as error:
                    self.observe(serialize(java), serialize(rust), select=1)
                self.assertEqual(error.exception.result, {"status": status, "reason": reason})
        java, rust = records()
        java[2][2] = "f" * 64
        with self.assertRaises(distributed.Stop) as error:
            self.observe(serialize(java), serialize(rust), select=1)
        self.assertEqual(error.exception.result["reason"], "span-binding")

    def test_missing_duplicate_truncated_and_oversized_output(self):
        java, rust = records()
        body = serialize(rust)
        for invalid, reason in ((body[:-1], "missing-record"),
                                (serialize(rust[:1]), "missing-record"),
                                (body + serialize(rust[1:]), "extra-record"),
                                (b"x" * 1024 + b"\n", "channel-limit"),
                                (b"\xff\n", "channel-fields")):
            with self.subTest(reason):
                with self.assertRaises(distributed.Stop) as error:
                    self.observe(serialize(java), invalid)
                self.assertEqual(error.exception.result["reason"], reason)

    def test_ready_and_eof_have_deadlines(self):
        with pipe(delay=0.02) as waiting:
            with self.assertRaises(distributed.Stop) as error:
                waiting.finish()
        self.assertEqual(error.exception.result["reason"], "channel-timeout")
        for value, reason in ((f"READY\t{SESSION}\twrong\t32123\n", "process-binding"),
                              (f"READY\t{SESSION}\t{RUST_FILE}\t65536\n", "loopback-port"),
                              ("LISTENER_UNAVAILABLE\n", "loopback-unavailable")):
            with self.subTest(reason), pipe(value.encode()) as channel:
                with self.assertRaises(distributed.Stop) as error:
                    distributed.ready(channel, SESSION, RUST_FILE)
                self.assertEqual(error.exception.result["reason"], reason)

    def test_http_response_must_echo_one_exact_context(self):
        incoming = distributed.traceparent(*CONTEXTS[0])
        for headers, status in [(None, "PARTIAL"), ([incoming, incoming], "MISMATCH"),
                                ([incoming.upper()], "MISMATCH")]:
            with self.subTest(headers), patch.object(distributed.http.client, "HTTPConnection") as conn:
                client = conn.return_value
                response = client.getresponse.return_value.__enter__.return_value
                response.headers.get_all.return_value = headers
                with self.assertRaises(distributed.Stop) as error:
                    distributed.exchange(49152, JAVA["route"], SESSION, incoming)
                self.assertEqual(error.exception.result, {"status": status, "reason": "response-traceparent"})
                conn.assert_called_once_with("127.0.0.1", 49152, timeout=4)
                client.request.assert_called_once_with("GET", JAVA["route"], headers={
                    "traceparent": incoming, "X-JJAM-Session": SESSION, "Connection": "close",
                })
                client.close.assert_called_once_with()


def manifest(work, java_route, rust_route):
    java_sha = distributed.digest((work / "front.jar").read_bytes())
    rust_sha = distributed.digest((work / "edge").read_bytes())
    data = json.dumps({
        "format": distributed.FORMAT,
        "java": dict(JAVA, sha256=java_sha, route=java_route),
        "rust": dict(RUST, sha256=rust_sha, route=rust_route),
    }).encode()
    (work / "approved.json").write_bytes(data)
    return distributed.digest(data)


def collector(work, approval, selected="1", report="result.html"):
    return subprocess.run(
        [sys.executable, "-m", distributed.__name__, "--approval", "approved.json",
         "--sha256", approval, "--jar", "front.jar", "--rust", "edge",
         "--report", report, "--select", selected],
        cwd=work, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, timeout=30,
    )


@unittest.skipUnless(sys.platform in ("darwin", "linux"), "macOS or Linux workspace required")
class CollectorTests(unittest.TestCase):
    def test_approval_and_both_files_checked_before_launch_and_stale_report_replaced(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            with zipfile.ZipFile(work / "front.jar", "w") as jar:
                jar.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
            (work / "edge").write_bytes(b"test binary")
            approval = manifest(work, JAVA["route"], RUST["route"])
            html = work / "result.html"
            for name, reason in (("approved.json", "approval-digest"), ("front.jar", "java-build"),
                                 ("edge", "rust-build")):
                with self.subTest(name):
                    html.write_text(MARKER + "<p>old trace</p>", encoding="utf-8")
                    input_path = work / name
                    original = input_path.read_bytes()
                    input_path.write_bytes(original + b"x")
                    result = collector(work, approval)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {"status": "MISMATCH", "reason": reason})
                    self.assertNotIn("old trace", html.read_text(encoding="utf-8"))
                    self.assertIn("실행 근거 불일치", html.read_text(encoding="utf-8"))
                    input_path.write_bytes(original)
            unrelated = work / "mine.html"
            unrelated.write_text("user html")
            result = collector(work, approval, report=unrelated.name)
            self.assertEqual(json.loads(result.stdout)["reason"], "unmanaged-report")
            self.assertEqual(unrelated.read_text(), "user html")

    def test_terminate_while_waiting_for_ready(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            with zipfile.ZipFile(work / "front.jar", "w") as jar:
                jar.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
            # A cooperating test executable that never announces its port.
            (work / "edge").write_text("#!/bin/sh\necho $$ > ../child.pid\nexec /bin/sleep 12\n")
            pin = manifest(work, JAVA["route"], RUST["route"])
            cmd = [sys.executable, "-B", "-m", distributed.__name__, "--approval", "approved.json",
                   "--sha256", pin, "--jar", "front.jar", "--rust", "edge", "--report", "result.html"]
            # Java is never launched before the first Rust READY.
            (work / "jdk/bin").mkdir(parents=True)
            (work / "jdk/bin/java").touch()
            env = dict(os.environ, PYTHONPATH=str(ROOT), JAVA_HOME=str(work / "jdk"))
            with subprocess.Popen(cmd, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=env) as proc:
                try:
                    pid_file = work / "child.pid"
                    deadline = time.monotonic() + 6
                    while not (pid_file.exists() and pid_file.read_text().strip()):
                        self.assertIsNone(proc.poll())
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.02)
                    child = int(pid_file.read_text())
                    proc.terminate()
                    stdout, stderr = proc.communicate(timeout=5)
                    self.assertEqual(proc.returncode, 1, stderr)
                    self.assertEqual(json.loads(stdout), {"status": "PARTIAL", "reason": "interrupted"})
                    with self.assertRaises(ProcessLookupError):
                        os.kill(child, 0)
                    self.assertFalse(any(path.is_dir() and path.name != "jdk" for path in work.iterdir()))
                    self.assertIn("interrupted", (work / "result.html").read_text())
                finally:
                    if proc.poll() is None:
                        proc.kill()

    def test_real_java_and_rust_over_two_loopback_requests(self):
        if not (os.environ.get("JAVA_HOME") and shutil.which("rustc")):
            if os.environ.get("REQUIRE_DISTRIBUTED_HTTP") == "1":
                self.fail("set JAVA_HOME and add rustc to PATH")
            self.skipTest("source the JDK/Rust environment")
        with tempfile.TemporaryDirectory() as temp:
            demo = subprocess.run(["sh", str(ROOT / "experiments/distributed/demo.sh"), "2"],
                                  cwd=ROOT, env={**os.environ, "TMPDIR": temp}, capture_output=True,
                                  text=True, timeout=35)
            self.assertFalse(demo.stderr, demo.stderr)
            candidates = list(Path(temp).glob("jjamtong-distributed.*"))
            self.assertEqual(len(candidates), 1, demo.stdout)
            work = candidates[0]
            result = json.loads((work / "result.json").read_text())
            if result == {"status": "PARTIAL", "reason": "loopback-unavailable"}:
                if os.environ.get("REQUIRE_DISTRIBUTED_HTTP") != "1":
                    self.skipTest("process could not bind loopback in this environment")
            self.assertEqual(demo.returncode, 0, demo.stdout)
            self.assert_matched(result, 2, 503, "/entry", "/health/detail")
            html = (work / "result.html").read_text(encoding="utf-8")
            self.assertIn("HTTP 오류 응답", html)
            self.assertIn(result["traceId"], html)
            for build in result["builds"].values():
                self.assertIn(build["sha256"], html)

            # The same SDKs and executables operate at different routes under a new approval.
            approval = manifest(work, "/other/nested/front", "/renamed")
            second = collector(work, approval)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            result2 = json.loads(second.stdout)
            self.assert_matched(result2, 1, 204, "/other/nested/front", "/renamed")
            self.assertNotEqual(result["sessionId"], result2["sessionId"])
            self.assertEqual(result2["approvalSha256"], approval)
            html = (work / "result.html").read_text(encoding="utf-8")
            self.assertNotIn(result["traceId"], html)
            self.assertNotIn("HTTP 오류 응답", html)
            self.assertIn(result2["traceId"], html)
            self.assertEqual([build["sha256"] for build in result2["builds"].values()],
                             [distributed.digest((work / file).read_bytes()) for file in ("front.jar", "edge")])

    def assert_matched(self, result, selection, status, inbound, downstream):
        self.assertEqual((result["status"], result["selected"], result["httpStatus"]),
                         ("MATCHED", selection, status))
        self.assertRegex(result["traceId"], r"^[0-9a-f]{32}$")
        root, client, server = result["spans"]
        self.assertEqual([part["httpStatus"] for part in result["spans"]], [status] * 3)
        self.assertEqual([part["route"] for part in result["spans"]], [inbound, downstream, downstream])
        self.assertEqual((root["spanId"], client["spanId"]),
                         (client["parentSpanId"], server["parentSpanId"]))
        self.assertEqual(len({root["parentSpanId"], root["spanId"], client["spanId"], server["spanId"]}), 4)
        self.assertLessEqual(client["offsetNs"] + client["durationNs"], root["durationNs"])
        self.assertLessEqual(server["durationNs"], client["durationNs"])


if __name__ == "__main__":
    unittest.main()
