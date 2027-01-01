"""Exercise the CLI against real LLVM IR from the local Rust compiler."""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from jjamtong.tools import rust_call_graph


ROOT = Path(__file__).resolve().parents[1]
RUSTC = os.environ.get("JJAMTONG_RUSTC") or shutil.which("rustc")
REVISION = "a" * 40

JNI_SOURCE = {
    "lib.rs": """
mod arithmetic;
#[no_mangle]
pub extern "system" fn Java_Lab_score(
    _env: *mut core::ffi::c_void, _class: *mut core::ffi::c_void, n: i32,
) -> i32 {
    arithmetic::score(n)
}
""",
    "arithmetic.rs": """
#[inline(never)]
pub fn score(n: i32) -> i32 {
    if n <= 0 { adjust(n) } else { score(n - 1) }
}
#[inline(never)]
fn adjust(n: i32) -> i32 { n + 1 }
""",
}

ROUTING_SOURCE = {
    "lib.rs": """
#[path = "parts/routing.rs"]
mod dispatch;
mod secondary {
    #[inline(never)]
    pub fn relay(n: i32) -> i32 { n + 2 }
}
extern "C" { fn outside(n: i32, ...) -> i32; }
#[export_name = "select_route"]
pub extern "C" fn select(cb: extern "C" fn(i32) -> i32, n: i32) -> i32 {
    dispatch::relay(n) + secondary::relay(n) + cb(n) + unsafe { outside(n, 17_i32) }
}
#[export_name = "/private/hidden-symbol"]
pub extern "C" fn protected_label(n: i32) -> i32 { n }
""",
    "parts/routing.rs": """
mod branch {
    #[inline(never)]
    pub fn transform(n: i32) -> i32 { n * 3 }
}
#[inline(never)]
pub fn relay(n: i32) -> i32 { branch::transform(n) }
""",
}


class RustCallGraph(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not RUSTC:
            raise unittest.SkipTest("local rustc missing (set JJAMTONG_RUSTC)")
        version = subprocess.check_output([RUSTC, "-V"], text=True, timeout=10)
        if not version.startswith("rustc 1.85.1 "):
            raise unittest.SkipTest("requires rustc 1.85.1 (set JJAMTONG_RUSTC)")
        cls.temp = tempfile.TemporaryDirectory(prefix="rust-call-graph-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.directory = Path(cls.temp.name)
        cls.jni = cls.emit("jni", "lab_sample", JNI_SOURCE)
        cls.routing = cls.emit("routing", "_other", ROUTING_SOURCE)

    @classmethod
    def emit(cls, layout, crate, files, *extra):
        source = cls.directory / layout
        for name, content in files.items():
            file = source / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content, encoding="utf-8")
        ir = source / "approved.ll"
        result = subprocess.run(
            [
                RUSTC, "lib.rs", "--crate-name", crate, "--crate-type", "cdylib",
                "--edition=2021", "--emit=llvm-ir", "-Copt-level=0", "-Ccodegen-units=1",
                "-Clto=off", "-Cdebuginfo=1", "-Csymbol-mangling-version=v0",
                "-Cpanic=abort", "-Coverflow-checks=off", "-o", ir, *extra,
            ],
            cwd=source, capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return ir

    def cli(self, ir, entry="Java_Lab_score", *, by_name=False, pin=None, extra=()):
        pin = pin if pin is not None else hashlib.sha256(ir.read_bytes()).hexdigest()
        result = subprocess.run(
            [
                sys.executable, "-B", "-m", "jjamtong.tools.rust_call_graph",
                "--ir", str(ir), "--sha256", pin, "--revision", REVISION, "--build", "build-local",
                "--entry-name" if by_name else "--entry-symbol", entry, *extra,
            ],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.stderr, "")
        self.assertNotIn(str(self.directory), result.stdout)
        self.assertNotIn("lib.rs", result.stdout)
        self.assertNotIn("hidden-symbol", result.stdout)
        self.assertNotIn("DICompileUnit", result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["observation"], "NOT_COLLECTED")
        return result.returncode, report

    @staticmethod
    def edges(report):
        names = {node["id"]: node["name"] for node in report["nodes"]}
        return [(names[row["caller"]], names[row["callee"]]) for row in report["directCandidates"]]

    def test_jni_multihop_and_recursion(self):
        code, report = self.cli(self.jni)
        self.assertEqual((code, report["status"]), (0, "FOUND"))
        self.assertEqual(
            set(self.edges(report)),
            {
                ("lab_sample::Java_Lab_score", "lab_sample::arithmetic::score"),
                ("lab_sample::arithmetic::score", "lab_sample::arithmetic::adjust"),
                ("lab_sample::arithmetic::score", "lab_sample::arithmetic::score"),
            },
        )
        self.assertEqual([node["depth"] for node in report["nodes"]], [0, 1, 2])
        self.assertEqual(report["unresolvedCalls"], [])
        provenance = report["provenance"]
        self.assertEqual(provenance["compiler"], rust_call_graph.PRODUCER)
        self.assertEqual(provenance["irSha256"], hashlib.sha256(self.jni.read_bytes()).hexdigest())
        self.assertEqual((provenance["build"], provenance["revision"]), ("build-local", REVISION))
        self.assertEqual(provenance["buildRevisionBinding"], "CALLER_DECLARED")

    def test_distinct_layout_with_same_function_names_and_unresolved_calls(self):
        code, report = self.cli(self.routing, "select_route")
        self.assertEqual((code, report["status"]), (0, "PARTIAL"))
        self.assertEqual(
            set(self.edges(report)),
            {
                ("_other::select", "_other::dispatch::relay"),
                ("_other::select", "_other::secondary::relay"),
                ("_other::dispatch::relay", "_other::dispatch::branch::transform"),
            },
        )
        self.assertEqual(
            [call["reason"] for call in report["unresolvedCalls"]],
            ["INDIRECT_CALL", "DECLARATION_ONLY"],
        )
        code, ambiguous = self.cli(self.routing, "relay", by_name=True)
        self.assertEqual((code, ambiguous["status"]), (2, "AMBIGUOUS"))
        self.assertEqual(
            {candidate["name"] for candidate in ambiguous["matches"]},
            {"_other::dispatch::relay", "_other::secondary::relay"},
        )
        code, exact = self.cli(self.routing, "_other::secondary::relay", by_name=True)
        self.assertEqual((code, exact["status"], self.edges(exact)), (0, "FOUND", []))
        code, missing = self.cli(self.routing, "trans", by_name=True)
        self.assertEqual((code, missing["status"]), (2, "UNKNOWN"))
        code, private = self.cli(self.routing, "protected_label", by_name=True)
        self.assertEqual((code, private["status"]), (0, "FOUND"))
        self.assertNotIn("symbol", private["nodes"][0])

    def test_foreign_generic_has_a_definition_in_the_artifact(self):
        source = {"lib.rs": """
#[no_mangle]
pub extern "C" fn probe(n: i32) -> i32 { std::hint::black_box(n) }
"""}
        ir = self.emit("foreign", "probe_owner", source)
        self.assertRegex(ir.read_text(), r"define internal .*black_box")
        code, report = self.cli(ir, "probe")
        self.assertEqual((code, report["status"]), (0, "PARTIAL"))
        self.assertEqual(report["directCandidates"], [])
        self.assertEqual(report["unresolvedCalls"][0]["reason"], "OUTSIDE_CRATE")

    def test_same_crate_name_does_not_prove_ownership(self):
        self.check_foreign_identity("", "OUTSIDE_CRATE")

    def test_exported_generic_has_no_crate_disambiguator(self):
        self.check_foreign_identity('#[export_name = "identity"] ', "UNKNOWN_OWNERSHIP")

    def test_custom_export_can_look_like_a_local_v0_symbol(self):
        source = ("#[inline(never)] pub fn identity<T>(n: T) -> T { n }\n"
                  '#[no_mangle] pub extern "C" fn probe(n: i32) -> i32 { identity(n) }')
        ir = self.emit("local-generic", "duplicate", {"lib.rs": source})
        symbol = re.search(r"^define internal .*@(_R[^ (]+identity[^ (]*)\(", ir.read_text(), re.M)[1]
        self.check_foreign_identity(f'#[export_name = "{symbol}"] ', "UNKNOWN_OWNERSHIP")
        code, report = self.cli(ir, "probe")
        self.assertEqual((code, report["status"]), (0, "PARTIAL"))
        self.assertEqual(report["directCandidates"], [])
        self.assertEqual(report["unresolvedCalls"][0]["reason"], "UNKNOWN_OWNERSHIP")

    def check_foreign_identity(self, attributes, reason):
        dependency = self.directory / "libduplicate.rlib"
        library = self.directory / "duplicate.rs"
        library.write_text(attributes + "#[inline(never)] pub fn identity<T>(n: T) -> T { n }", encoding="utf-8")
        subprocess.run(
            [
                RUSTC, library, "--crate-name", "duplicate", "--crate-type", "rlib",
                "-Cmetadata=dependency", "-Cdebuginfo=1", "-Csymbol-mangling-version=v0",
                "-Cpanic=abort", "-o", dependency,
            ],
            check=True, capture_output=True, text=True, timeout=30,
        )
        ir = self.emit(
            "same-name", "duplicate",
            {"lib.rs": '#[no_mangle] pub extern "C" fn probe(n: i32) -> i32 { other::identity(n) }'},
            "--extern", f"other={dependency}",
        )
        self.assertRegex(ir.read_text(), r"define internal .*identity")
        code, report = self.cli(ir, "probe")
        self.assertEqual((code, report["status"]), (0, "PARTIAL"))
        self.assertEqual(report["directCandidates"], [])
        self.assertEqual(report["unresolvedCalls"][0]["reason"], reason)

    def test_invoke_uses_exact_defined_target(self):
        ir = self.emit("unwind", "sample_unwind", JNI_SOURCE, "-Cpanic=unwind", "-Coverflow-checks=on")
        self.assertRegex(ir.read_text(), r"invoke i32 @_R\w+score\(")
        code, report = self.cli(ir)
        self.assertEqual((code, report["status"]), (0, "PARTIAL"))
        self.assertIn(
            ("sample_unwind::Java_Lab_score", "sample_unwind::arithmetic::score"),
            self.edges(report),
        )
        self.assertIn("DECLARATION_ONLY", {call["reason"] for call in report["unresolvedCalls"]})

    def test_bounds_stop_at_existing_calls(self):
        for option, value, limit in (
            ("--max-depth", "1", "MAX_DEPTH"),
            ("--max-nodes", "1", "MAX_NODES"),
            ("--max-calls", "1", "MAX_CALLS"),
        ):
            with self.subTest(option=option):
                code, report = self.cli(self.jni, extra=(option, value))
                self.assertEqual((code, report["status"], report["limitsReached"]), (0, "PARTIAL", [limit]))
                node_ids = {node["id"] for node in report["nodes"]}
                for edge in report["directCandidates"]:
                    self.assertTrue({edge["caller"], edge["callee"]} <= node_ids)
        code, leaf = self.cli(self.jni, "adjust", by_name=True, extra=("--max-depth", "0"))
        self.assertEqual((code, leaf["status"], leaf["limitsReached"]), (0, "FOUND", []))

    def test_rejects_missing_and_mismatching_input_or_producer(self):
        code, mismatch = self.cli(self.jni, pin="f" * 64)
        self.assertEqual((code, mismatch["status"], mismatch["reason"]), (2, "MISMATCH", "IR_SHA256"))
        self.assertNotIn("directCandidates", mismatch)
        wrong = self.directory / "changed.ll"
        wrong.write_bytes(self.jni.read_bytes().replace(b"rustc version 1.85.1", b"rustc version 1.85.0"))
        code, compiler = self.cli(wrong)
        self.assertEqual((code, compiler["status"], compiler["reason"]), (2, "UNSUPPORTED", "RUSTC_VERSION"))
        code, missing = self.cli(self.directory / "absent.ll", pin="f" * 64)
        self.assertEqual((code, missing["status"], missing["reason"]), (2, "UNKNOWN", "INPUT_UNAVAILABLE"))
        code, invalid = self.cli(self.jni, extra=("--revision", "/private/hidden-symbol"))
        self.assertEqual((code, invalid["status"], invalid["reason"]), (2, "INVALID", "CLI_ARGUMENTS"))

    def test_callee_operand_grammar_does_not_use_argument_symbols(self):
        for instruction, expected in (
            ("i32 (ptr, ...) @target(ptr @argument, i32 1)", ("target", None)),
            ('i32 @"quoted @fake("(i32 1)', ('"quoted @fake("', None)),
            ("i32 %fp(ptr @argument)", (None, "INDIRECT_CALL")),
            ("i32 inttoptr (i64 47 to ptr)(ptr @argument)", (None, "COMPLEX_CALLEE")),
            ('void asm sideeffect "", "r"(ptr @argument)', (None, "COMPLEX_CALLEE")),
        ):
            with self.subTest(instruction=instruction):
                self.assertEqual(rust_call_graph.callee(instruction), expected)


if __name__ == "__main__":
    unittest.main()
