"""Local request consumer, including two actual JVM launches and stale-channel cases."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from jjamtong.collectors.trace_ingest import first_request as probe

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "jjamtong/sdk/java/request-capture/src/main/java/io/jjamtong/requestcapture/RequestCapture.java"
APP = ROOT / "experiments/first_request/LocalHttpApp.java"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


class LocalRequest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = os.environ.get("JAVA_HOME")
        if not home:
            raise unittest.SkipTest("JAVA_HOME must point to JDK 17 or 21")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        cls.builds = {}
        for name, body in (("LocalHttpApp", "child.run(requests::incrementAndGet);"),
                           ("Other", 'child.run(() -> {throw new RuntimeException("raw-secret");});'),
                           ("Incomplete", "requests.incrementAndGet();")):
            folder = cls.base / name
            folder.mkdir()
            package = "sample" if name == "LocalHttpApp" else "another.component"
            source = folder / (name + ".java")
            source.write_text(APP.read_text().replace("sample;", package + ";")
                              .replace("LocalHttpApp", name).replace("child.run(requests::incrementAndGet);", body))
            main = package + "." + name
            for tool, args in [("javac", ["-Xlint:all", "-Werror", "-d", "classes", SDK, source]),
                               ("jar", ["--create", "--file", "app.jar", "--main-class", main, "-C", "classes", "."])]:
                binary = Path(home) / "bin" / (tool + ".exe" if os.name == "nt" else tool)
                subprocess.run([binary, *args], cwd=folder, check=True, timeout=25)
            cls.builds[name] = (main, (folder / "app.jar").read_bytes())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.report = self.cwd / "report.html"
        self.jar = self.cwd / "app.jar"
        self.approval = self.cwd / "approval.json"
        self.install("LocalHttpApp")

    def install(self, name):
        main, jar = self.builds[name]
        self.jar.write_bytes(jar)
        self.data = dict(format="java-http-pair-v1", buildId="immutable:17", buildFingerprint=digest(self.jar),
                         handler=main, route="/inventory/check")

    def invoke(self, status, *extra, pin=None):
        self.approval.write_text(json.dumps(self.data))
        cmd = [sys.executable, "-B", "-m", "jjamtong.collectors.trace_ingest", "first-request",
               "--jar", "app.jar", "--report", "report.html", "--approval", "approval.json",
               "--sha256", pin or digest(self.approval), *extra]
        proc = subprocess.run(cmd, cwd=self.cwd, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                              capture_output=True, timeout=24, text=True)
        self.assertEqual(proc.stderr, "")
        result = json.loads(proc.stdout)
        self.assertEqual(result["status"], status, result)
        self.assertEqual(proc.returncode, int(status != "MATCHED"))
        html = self.report.read_text(encoding="utf-8")
        self.assertIn(status, html)
        self.assertNotIn("raw-secret", html + proc.stdout)
        if status != "MATCHED":
            self.assertNotIn("MATCHED", html)
            self.assertNotIn("requestId", result)
            self.assertNotIn("immutable:17", html)
        return result

    def test_two_executions_and_stale_page_replacement(self):
        first = self.invoke("MATCHED")
        second = self.invoke("MATCHED", "--select", "2")
        self.assertEqual((first["httpStatus"], second["selected"]), (204, 2))
        for key in ("sessionId", "requestId"):
            self.assertNotEqual(first[key], second[key])
            self.assertNotIn(first[key], self.report.read_text())
        self.assertLessEqual(second["childOffsetNs"] + second["childDurationNs"], second["durationNs"])
        self.jar.write_bytes(self.builds["Other"][1])
        self.invoke("MISMATCH")
        self.assertNotIn(second["requestId"], self.report.read_text())

    def test_different_handler_and_failed_operation(self):
        self.install("Other")
        self.data["route"] = "/jobs"
        self.assertEqual(self.invoke("MATCHED")["httpStatus"], 500)
        self.install("Incomplete")
        self.invoke("PARTIAL")

    def test_invalid_options_and_output_scope(self):
        self.invoke("MATCHED")
        self.invoke("RESTRICTED", "--report", "report.html", "--jar", "../app.jar")
        self.invoke("UNKNOWN", "--invalid")
        self.report.unlink()
        outside = self.cwd.parent / "unrelated.html"
        outside.write_bytes(b"keep")
        if os.name == "posix":
            self.report.symlink_to(outside)
            command = [sys.executable, "-B", "-m", "jjamtong.collectors.trace_ingest", "first-request",
                       "--report", "report.html"]
            proc = subprocess.run(command, cwd=self.cwd, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                                  capture_output=True, timeout=10)
            self.assertEqual(json.loads(proc.stdout)["status"], "RESTRICTED")
            self.assertEqual(outside.read_bytes(), b"keep")

    def test_approval_and_limits(self):
        self.invoke("MISMATCH", pin="d" * 64)
        self.invoke("RESTRICTED", "--jar", "../app.jar")
        self.invoke("UNKNOWN", "--select", "3")
        self.data["handler"] = "other.Unknown"
        self.invoke("UNSUPPORTED")
        del self.data["handler"]
        self.invoke("UNKNOWN")
        self.data["notes"] = "x" * 8193
        self.invoke("PARTIAL")

    def test_catalog_pin_selects_declared_module(self):
        catalog = json.loads((ROOT / "specs/examples/service-repository-catalog-v1.json").read_bytes())
        link = catalog["links"][0]
        catalog["links"] = [link]
        link.update(role="source", pathScope="sub/app")
        link["provenance"]["version"] = dict(revision="rev-97", modulePath="sub/app")
        file = self.cwd / "catalog.json"
        file.write_text(json.dumps(catalog))
        self.data["registration"] = dict(tenantId=catalog["tenantId"], serviceId=link["serviceId"],
                                         snapshotId=catalog["snapshotId"], sha256=digest(file))
        self.invoke("UNKNOWN")
        result = self.invoke("MATCHED", "--snapshot", file.name)
        self.assertEqual(result["registration"]["modulePath"], "sub/app")
        self.assertIn("rev-97", self.report.read_text())
        file.write_bytes(file.read_bytes() + b" ")
        self.invoke("UNKNOWN", "--snapshot", file.name)


class Channel(unittest.TestCase):
    def run_pair(self, second, extra=b"", echo="two"):
        proc = MagicMock()
        proc.wait.return_value = 0
        proc.stdout = BytesIO(b"READY\tnow\tjar\tcode.Job\t1000\n"
                              b"SPAN\tnow\tjar\tone\t204\t50\t1\t15\n" + second + extra)
        with patch.object(probe.http.client, "HTTPConnection") as client:
            response = client.return_value.getresponse.return_value.__enter__.return_value
            response.getheader.side_effect = ["one", echo]
            response.status = 204
            result = probe.observe(proc, dict(buildFingerprint="jar", handler="code.Job", route="/"),
                                   "now", ["one", "two"])
        return result

    def test_listener_unavailable(self):
        with self.assertRaises(probe.Stop) as error:
            probe.frame(BytesIO(b"LISTENER_UNAVAILABLE\n"), "READY", 5)
        self.assertEqual(error.exception.result, dict(status="PARTIAL", reason="loopback-unavailable"))

    def test_refuse_previous_session_or_different_request_on_same_pipe(self):
        row = b"SPAN\tnow\tjar\ttwo\t204\t40\t1\t30\n"
        self.assertEqual([r["requestId"] for r in self.run_pair(row)], ["one", "two"])
        for field in (b"now", b"two", b"jar"):
            with self.assertRaises(probe.Stop) as error:
                self.run_pair(row.replace(field, b" "))
            self.assertEqual(error.exception.result["status"], "UNKNOWN")
        for before, after in [(b"now", b"old"), (b"two", b"one"), (b"jar", b"old"), (b"30", b"40")]:
            with self.assertRaises(probe.Stop) as error:
                self.run_pair(row.replace(before, after))
            self.assertEqual(error.exception.result["status"], "MISMATCH")
        for args in ((row, row), (row, b"", "one"), (row, b"", None), (row[:-1],), (b"a"*1025,)):
            with self.assertRaises(probe.Stop):
                self.run_pair(*args)
