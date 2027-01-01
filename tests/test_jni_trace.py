"""Exercise an instrumented native call, including a second build of the same export."""
from io import BytesIO
import json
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
        variants = (("original", "", ""), ("other", "wrapping_mul(2)", "wrapping_mul(3)"),
                    ("skip", "let _ = span.finish();", "drop(span);"),
                    ("wrong", "high, low)", "high, !low)"),
                    ("empty", 'parent.and_then(|parent| parent.function("score"))', "parent.and(None)"),
                    ("overflow", "adjust(adjusted, span.as_mut())",
                     "for _ in 0..8 { adjust(adjusted, span.as_mut()); }\n    adjust(adjusted, span.as_mut())"),
                    ("leaked", "adjust(adjusted, span.as_mut())",
                     'std::mem::forget(span.as_mut().and_then(|parent| parent.function("adjust")));\n'
                     "    adjust(adjusted, span.as_mut())"))
        for variant, before, after in variants:
            (cls.base / "lab.rs").write_text(source.replace(before, after))
            run(*rust, "--crate-type=cdylib", "--extern", "request_capture=librequest_capture.rlib",
                "lab.rs", "-o", variant + cls.name)

        nested = cls.base / "component"
        nested.mkdir()
        java_source = (examples / "Lab.java").read_text().replace("Lab", "Engine").replace("score", "runScore")
        java_source = java_source.replace("    public void handle", "    private int calls;\n\n    public void handle")
        java_source = java_source.replace("        child.runNative", "        int input = ++calls == 1 ? -4 : 4;\n"
                                          "        child.runNative").replace("high, low, 4", "high, low, input")
        (nested / "Engine.java").write_text("package org.calc;\n" + java_source)
        run(java / "javac", "-d", "nested", SDK, nested / "Engine.java")
        run(java / "jar", "--create", "--file", "nested.jar", "--main-class", "org.calc.Engine",
            "-C", "nested", ".")
        (nested / "entry.rs").write_text('''
use request_capture::{FunctionSpan, Span};
use std::ffi::c_void;

mod pipeline {
    use super::{FunctionSpan, Span};

    pub fn dispatch(input: i32, root: Option<&mut Span>) -> i32 {
        let mut call = root.and_then(|root| root.function("pipeline::dispatch"));
        if input < 0 {
            return invert(input, call.as_mut());
        }
        prepare(input, call.as_mut())
    }

    fn invert(input: i32, parent: Option<&mut FunctionSpan<'_>>) -> i32 {
        let _call = parent.and_then(|parent| parent.function("pipeline::invert"));
        6 - input
    }

    fn prepare(input: i32, parent: Option<&mut FunctionSpan<'_>>) -> i32 {
        let mut call = parent.and_then(|parent| parent.function("pipeline::prepare"));
        add_margin(input, call.as_mut())
    }

    fn add_margin(input: i32, parent: Option<&mut FunctionSpan<'_>>) -> i32 {
        let _call = parent.and_then(|parent| parent.function("pipeline::add_margin"));
        input + 6
    }
}

#[no_mangle]
pub extern "system" fn Java_org_calc_Engine_runScore(
    _env: *mut c_void, _class: *mut c_void, high: i64, low: i64, input: i32,
) -> i32 {
    let mut root = unsafe { request_capture::begin(Java_org_calc_Engine_runScore as *const (), high, low) };
    let result = pipeline::dispatch(input, root.as_mut());
    if input >= 0 {
        check(result, root.as_mut());
    }
    if let Some(root) = root {
        let _ = root.finish();
    }
    result
}

fn check(result: i32, root: Option<&mut Span>) {
    let _call = root.and_then(|root| root.function("check"));
    assert_eq!(result, 10);
}
''')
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
        self.assertNotIn("spans", first["native"])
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

    def test_internal_calls_cli_and_html(self):
        self.data["native"]["functions"] = ["score", "adjust", "fallback"]
        result = self.invoke("MATCHED", *self.args, "--select", "2")
        self.assertEqual(self.call_tree(result["native"]["spans"]),
                         [(1, 0, "score"), (2, 1, "adjust"), (3, 1, "adjust")])
        html = self.report.read_text()
        self.assertIn("요청 2 / 2", html)
        self.assertEqual(html.count("<code>adjust</code>"), 2)
        self.assertNotIn("fallback", html + str(result))

        self.install("empty")
        self.data["native"]["functions"] = ["score", "adjust", "fallback"]
        self.assertEqual(self.invoke("PARTIAL", *self.args, "--select", "2")["reason"], "native-functions-incomplete")
        self.assertIn("선택한 요청 2 / 2 · 두 요청의 기록을 모두 검증해야", self.report.read_text())
        self.assertIn("Rust 내부 호출 기록을 완성하지 못했습니다", self.report.read_text())
        self.assertNotIn("<code>adjust</code>", self.report.read_text())

        shutil.copyfile(self.base / "nested.jar", self.jar)
        self.install("nested")
        self.data.update(handler="org.calc.Engine", buildFingerprint=digest(self.jar))
        self.data["native"].update(symbol="Java_org_calc_Engine_runScore", functions=[
            "pipeline::dispatch", "pipeline::invert", "pipeline::prepare", "pipeline::add_margin", "check"])
        first = self.invoke("MATCHED", *self.args, "--select", "1")
        self.assertEqual(self.call_tree(first["native"]["spans"]),
                         [(1, 0, "pipeline::dispatch"), (2, 1, "pipeline::invert")])
        second = self.invoke("MATCHED", *self.args, "--select", "2")
        self.assertEqual(self.call_tree(second["native"]["spans"]), [
            (1, 0, "pipeline::dispatch"), (2, 1, "pipeline::prepare"),
            (3, 2, "pipeline::add_margin"), (4, 0, "check")])
        html = self.report.read_text()
        self.assertIn("pipeline::add_margin", html)
        self.assertNotIn(first["requestId"], html + str(second))
        self.assertNotIn("pipeline::invert", html + str(second))

    @staticmethod
    def call_tree(spans):
        return [(span["spanId"], span["parentSpanId"], span["function"]) for span in spans]

    def test_function_approval_rejects_invalid_allowlists(self):
        for functions in (None, [], "score", ["score", "score"], ["../raw-secret.rs"],
                          ["a" * 65], list("abcdefghi"), [{}]):
            with self.subTest(functions=functions):
                self.data["native"]["functions"] = functions
                error = self.invoke("UNKNOWN", *self.args)
                self.assertEqual(error["reason"], "native-functions-approval")

    def test_actual_rust_emits_scopes_without_http(self):
        session = "1" * 32
        request = "00000000000000010000000000000002"
        command = [sys.executable, "-B", "-c", '''
import ctypes
import sys
entry = getattr(ctypes.CDLL("./probe.native"), sys.argv[1])
entry.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int64, ctypes.c_int64, ctypes.c_int32]
assert entry(None, None, 1, 2, int(sys.argv[2])) == 10
''']

        def capture(variant, symbol="Java_Lab_score", value=4, functions="score,adjust,fallback"):
            shutil.copyfile(self.base / (variant + self.name), self.cwd / "probe.native")
            env = dict(os.environ, JJAM_SESSION=session)
            env.pop("JJAM_NATIVE_FUNCTIONS", None)
            if functions is not None:
                env["JJAM_NATIVE_FUNCTIONS"] = functions
            return subprocess.check_output([*command, symbol, str(value)], cwd=self.cwd, env=env, timeout=10)

        def read_calls(data, symbol, functions):
            stream = BytesIO(data)
            sid, rid, observed, elapsed = probe.frame(stream, "RUST", 5)
            self.assertEqual((sid, rid, observed), (session, request, symbol))
            spans = (probe.native_functions(stream, session, request, functions.split(","), int(elapsed))
                     if functions is not None else [])
            self.assertEqual(stream.read(), b"")
            return self.call_tree(spans)

        for variant in ("original", "empty", "overflow", "leaked"):
            with self.subTest(variant=variant):
                data = capture(variant)
                if variant != "original":
                    self.assertEqual(data, b"FUNCTIONS_PARTIAL\n")
                    continue
                self.assertEqual(read_calls(data, "Java_Lab_score", "score,adjust,fallback"),
                                 [(1, 0, "score"), (2, 1, "adjust"), (3, 1, "adjust")])

        self.assertEqual(capture("original", functions="score"), b"FUNCTIONS_PARTIAL\n")
        self.assertEqual(read_calls(capture("original", functions=None), "Java_Lab_score", None), [])
        symbol = "Java_org_calc_Engine_runScore"
        allowed = "pipeline::dispatch,pipeline::invert,pipeline::prepare,pipeline::add_margin,check"
        self.assertEqual(read_calls(capture("nested", symbol, -4, allowed), symbol, allowed),
                         [(1, 0, "pipeline::dispatch"), (2, 1, "pipeline::invert")])
        self.assertEqual(read_calls(capture("nested", symbol, 4, allowed), symbol, allowed), [
            (1, 0, "pipeline::dispatch"), (2, 1, "pipeline::prepare"),
            (3, 2, "pipeline::add_margin"), (4, 0, "check")])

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
    def test_function_frames_must_match_both_requests(self):
        proc = MagicMock()
        proc.wait.return_value = 0
        record = dict(buildFingerprint="jar", handler="Task", route="/work",
                      native=dict(sha256="lib", symbol="Java_Task_op", functions=["top", "leaf"]))
        frames = b"FUNCTIONS\tnow\ttwo\t3\t1,0,1,9,top;2,1,2,1,leaf;3,1,4,3,leaf\n"
        span = b"SPAN\tnow\tjar\ttwo\t204\t50\t1\t15\n"
        pair = b"JNI\ttwo\nRUST\tnow\ttwo\tJava_Task_op\t12\n" + frames + span
        first = pair.replace(b"two", b"one").replace(b"3\t1,0,1,9,top;2,1,2,1,leaf;3,1,4,3,leaf",
                                                      b"1\t1,0,1,1,leaf")
        preamble = b"LOADED\tlib\nREADY\tnow\tjar\tTask\t1000\n"

        def observe(second, first_request=first):
            proc.stdout = BytesIO(preamble + first_request + second)
            with patch.object(probe.http.client, "HTTPConnection") as client:
                response = client.return_value.getresponse.return_value.__enter__.return_value
                response.getheader.side_effect = ["one", "two"]
                response.status = 204
                return probe.observe(proc, record, "now", ["one", "two"])

        first_result, second_result = observe(pair)
        self.assertEqual([row["function"] for row in first_result["native"]["spans"]], ["leaf"])
        self.assertEqual(second_result["native"]["spans"][-1],
                         dict(spanId=3, parentSpanId=1, function="leaf", offsetNs=4, durationNs=3))
        html = probe.render(dict(record, **second_result, status="MATCHED", selected=2,
                                 buildId="build", approvalSha256="approval", source="child-stdout"))
        self.assertIn("요청 2 / 2 · <code>two</code>", html)
        self.assertNotIn("<code>one</code>", html)
        self.assertIn('<th scope="row">3</th><td><code>leaf</code></td><td>1</td><td>3 ns</td>', html)
        invalid = (
            (b"JNI\ttwo", b"JNI\tone", "native-parent"),
            (b"RUST\tnow\ttwo", b"RUST\tnow\tone", "native-binding"),
            (b"SPAN\tnow\tjar\ttwo", b"SPAN\tnow\tjar\tone", "request-binding"),
            (b"\ttwo\t3", b"\tone\t3", "native-functions-binding"),
            (b"FUNCTIONS\tnow", b"FUNCTIONS\told", "native-functions-binding"),
            (b"3,1,4,3,leaf", b"3,3,4,3,leaf", "native-functions-parent"),
            (b"2,1,2,1,leaf;3,1,4,3,leaf", b"2,0,10,1,leaf;3,1,11,1,leaf", "native-functions-parent"),
            (b"3,1,4,3,leaf", b"2,1,4,3,leaf", "native-functions-order"),
            (b",top;", b",other;", "native-functions-name"),
            (b"3,1,4,3,leaf", b"3,1,2,1,leaf", "native-functions-timing"),
            (b"3,1,4,3,leaf", b"3,1,4,7,leaf", "native-functions-timing"),
            (b"1,0,1,9,top", b"1,0,1,12,top", "native-functions-timing"),
            (b";3,1,4,3,leaf", b"", "native-functions-count"),
            (b"\t3\t", b"\t9\t", "native-functions-count"),
            (b"\t3\t", b"\t0\t", "native-functions-count"),
            (frames, b"", "channel-fields"),
            (frames, frames + frames, "channel-fields"),
            (frames, b"F" * 1025 + b"\n", "incomplete-channel"),
        )
        for before, after, reason in invalid:
            with self.subTest(reason=reason, after=after[:40]), self.assertRaises(probe.Stop) as error:
                observe(pair.replace(before, after))
            self.assertEqual(error.exception.result["reason"], reason)
            messages = {
                "native-parent": "JNI 진입 기록의 요청이 다릅니다",
                "native-binding": "Rust 진입 기록의 세션",
                "request-binding": "Java 실행 기록과 요청",
                "native-functions-order": "호출 순번이 예상한 순서와 다릅니다",
                "native-functions-name": "함수 이름이 승인 목록에 없습니다",
                "channel-fields": "예상한 기록이 없거나",
                "incomplete-channel": "길이 제한을 넘었습니다",
            }
            if reason in messages:
                with patch.object(probe, "launch", side_effect=error.exception), \
                        patch.object(probe, "local", return_value=Path("unused.html")), \
                        patch.object(probe, "publish") as publish, patch("builtins.print") as output:
                    self.assertEqual(probe.main([
                        "--report", "unused.html", "--native-library", "lib.so", "--select", "2"]), 1)
                result = json.loads(output.call_args.args[0])
                self.assertEqual((result["selected"], result["reason"]), (2, reason))
                page = probe.render(publish.call_args.args[1])
                self.assertIn("선택한 요청 2 / 2 · 두 요청의 기록을 모두 검증해야", page)
                self.assertIn(messages[reason], page)
        with self.assertRaises(probe.Stop):
            observe(pair, first.split(b"FUNCTIONS", 1)[0] + span)
        with self.assertRaises(probe.Stop) as extra:
            observe(pair + frames)
        self.assertEqual(extra.exception.result["reason"], "extra-record")

        del record["native"]["functions"]
        with self.assertRaises(probe.Stop):
            observe(pair)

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
