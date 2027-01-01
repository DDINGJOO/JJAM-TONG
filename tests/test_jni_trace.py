"""Exercise an instrumented native call, including a second build of the same export."""
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from test_first_local_trace import ROOT, SDK, digest, probe
import test_first_local_trace


@unittest.skipUnless(os.getenv("JAVA_HOME") and shutil.which("rustc") and sys.platform in ("darwin", "linux"),
                     "requires a local JDK and rustc on macOS or Linux")
class NativeRequest(unittest.TestCase):
    invoke = test_first_local_trace.LocalRequest.invoke

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        java = Path(os.environ["JAVA_HOME"]) / "bin"
        examples = ROOT / "experiments/first_request"
        cls.name = "liblab" + (".dylib" if sys.platform == "darwin" else ".so")

        def run(*args):
            subprocess.run(args, cwd=cls.base, check=True, timeout=30)

        run(java / "javac", "-Xlint:all", "-Werror", "-d", "classes", SDK, examples / "Lab.java")
        run(java / "jar", "--create", "--file", "app.jar", "--main-class", "Lab", "-C", "classes", ".")
        rust = ["rustc", "--edition=2021", "-Dwarnings"]
        run(*rust, "--crate-type=rlib", ROOT / "jjamtong/sdk/rust/request_capture.rs")
        source = (examples / "lab.rs").read_text()
        for variant, before, after in (("original", "", ""), ("other", "wrapping_mul(2)", "wrapping_mul(3)"),
                                       ("skip", "let _ = span.finish();", "drop(span);"),
                                       ("wrong", "high, low)", "high, !low)")):
            (cls.base / "lab.rs").write_text(source.replace(before, after))
            run(*rust, "--crate-type=cdylib", "--extern", "request_capture=librequest_capture.rlib",
                "lab.rs", "-o", variant + cls.name)

        nested = cls.base / "component"
        nested.mkdir()
        (nested / "Engine.java").write_text("package org.calc;\n" + (examples / "Lab.java").read_text()
                                             .replace("Lab", "Engine").replace("score", "runScore"))
        run(java / "javac", "-d", "nested", SDK, nested / "Engine.java")
        run(java / "jar", "--create", "--file", "nested.jar", "--main-class", "org.calc.Engine",
            "-C", "nested", ".")
        (nested / "entry.rs").write_text(source.replace("Java_Lab_score", "Java_org_calc_Engine_runScore"))
        run(*rust, "--crate-type=cdylib", "--extern", "request_capture=librequest_capture.rlib",
            nested / "entry.rs", "-o", "nested" + cls.name)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.report = self.cwd / "report.html"
        self.approval = self.cwd / "approval.json"
        self.jar = self.cwd / "app.jar"
        shutil.copyfile(self.base / "app.jar", self.jar)
        self.library = self.cwd / self.name
        self.data = dict(format="java-http-pair-v1", buildId="local", buildFingerprint=digest(self.jar),
                         handler="Lab", route="/score")
        self.install("original")
        self.args = ("--native-library", self.name)

    def install(self, variant):
        shutil.copyfile(self.base / (variant + self.name), self.library)
        self.data["native"] = dict(sha256=digest(self.library), symbol="Java_Lab_score")

    def test_same_jar_two_libraries(self):
        first = self.invoke("MATCHED", *self.args, "--select", "2")
        self.assertEqual(first["httpStatus"], 204)
        self.assertEqual(first["native"]["sha256"], digest(self.library))
        self.assertLessEqual(first["native"]["durationNs"], first["childDurationNs"])
        self.assertIn("Java_Lab_score", self.report.read_text())
        shutil.copyfile(self.base / ("other" + self.name), self.library)
        self.assertEqual(self.invoke("MISMATCH", *self.args)["reason"], "native-build")
        self.assertNotIn("Java_Lab_score", self.report.read_text())
        self.install("other")
        other = self.invoke("MATCHED", *self.args)
        self.assertEqual(other["httpStatus"], 500)
        self.assertEqual(first["buildFingerprint"], other["buildFingerprint"])
        self.assertNotEqual(first["native"]["sha256"], other["native"]["sha256"])

    def test_packaged_handler(self):
        shutil.copyfile(self.base / "nested.jar", self.jar)
        self.install("nested")
        self.data.update(handler="org.calc.Engine", buildFingerprint=digest(self.jar))
        self.data["native"]["symbol"] = "Java_org_calc_Engine_runScore"
        result = self.invoke("MATCHED", *self.args)
        self.assertEqual(result["httpStatus"], 204)
        self.assertIn("Java_org_calc_Engine_runScore", self.report.read_text())

    def test_no_fallback(self):
        self.invoke("UNKNOWN")
        self.data["native"]["symbol"] = "Java_Another_entry"
        self.invoke("MISMATCH", *self.args)
        self.install("skip")
        self.invoke("UNKNOWN", *self.args)
        self.install("wrong")
        self.invoke("MISMATCH", *self.args)
        del self.data["native"]
        self.assertEqual(self.invoke("UNKNOWN")["reason"], "native-approval")
        self.invoke("UNKNOWN", *self.args)


class NativeChannel(unittest.TestCase):
    def test_reject_stale_replayed_or_impossible_span(self):
        proc = MagicMock()
        proc.wait.return_value = 0
        record = dict(buildFingerprint="jar", handler="Task", route="/work",
                      native=dict(sha256="lib", symbol="Java_Task_op"))
        frame = b"RUST\tnow\tone\tJava_Task_op\t12\n"
        pair = b"JNI\tone\n" + frame + b"SPAN\tnow\tjar\tone\t204\t50\t1\t15\n"
        stream = b"LOADED\tlib\nREADY\tnow\tjar\tTask\t1000\n" + pair + pair.replace(b"one", b"two")
        for before, after in [(b"lib", b"other"), (b"JNI\tone", b"JNI\ttwo"), (frame, frame + frame),
                              (frame, frame.replace(b"now", b"old")), (b"12", b"16"), (b"12", b"-1"),
                              (b"RUST\tnow\ttwo", b"RUST\tnow\tone")]:
            proc.stdout = BytesIO(stream.replace(before, after, 1))
            with self.subTest(before=before, after=after), patch.object(probe.http.client, "HTTPConnection") as c:
                response = c.return_value.getresponse.return_value.__enter__.return_value
                response.getheader.side_effect = ["one", "two"]
                response.status = 204
                with self.assertRaises(probe.Stop):
                    probe.observe(proc, record, "now", ["one", "two"])
