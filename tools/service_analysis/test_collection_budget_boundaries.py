"""Independent budget edges and real child reaping, separate from implementation tests."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from . import collect
from .test_application_discovery import JAVA_HOME


class CollectionBudgetBoundaryTests(unittest.TestCase):
    @unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 required")
    def test_java_utf8_serialization_cap_and_previous_result_preservation(self):
        compiler = collect.compile_helper(JAVA_HOME)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "OutputBudgetProbe.java"
            source.write_text('''import java.nio.file.*;
import java.nio.charset.StandardCharsets;
class OutputBudgetProbe {
  public static void main(String[] args) throws Exception {
    Path root=Path.of(args[0]);
    var value=SourceIndex.obj("text","한");
    int exact=(SourceIndex.JSON.toJson(value)+"\\n").getBytes(StandardCharsets.UTF_8).length;
    SourceIndex.writeSnapshot(root.resolve("exact.json"),value,exact);
    if(Files.size(root.resolve("exact.json"))!=exact)throw new AssertionError("UTF-8 equality");
    try { SourceIndex.writeSnapshot(root.resolve("over.json"),value,exact-1); throw new AssertionError("accepted oversized output"); }
    catch(java.io.IOException|com.google.gson.JsonIOException expected) {}
    if(Files.exists(root.resolve("over.json")))throw new AssertionError("partial file retained");
    Path previous=root.resolve("previous.json");Files.writeString(previous,"previous-result");
    try { SourceIndex.writeSnapshot(previous,value,exact); throw new AssertionError("overwrote previous result"); }
    catch(FileAlreadyExistsException expected) {}
    if(!Files.readString(previous).equals("previous-result"))throw new AssertionError("previous result changed");
  }
}
''', encoding="utf-8")
            classpath = str(compiler) + ":" + str(collect.DEPS / "*")
            subprocess.run([str(JAVA_HOME / "bin/javac"), "-cp", classpath,
                            "-d", str(root), str(source)], check=True, capture_output=True, timeout=60)
            run = subprocess.run([str(JAVA_HOME / "bin/java"), "-cp", str(root) + ":" + classpath,
                                  "OutputBudgetProbe", str(root)], capture_output=True, text=True, timeout=20)
            self.assertEqual(0, run.returncode, run.stderr)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX named pipe required")
    def test_non_regular_java_path_is_not_counted_as_a_source_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/main/java"
            source.mkdir(parents=True)
            os.mkfifo(source / "NotARegularFile.java")
            self.assertEqual((), collect.selected_source_inputs(root, None,
                             collect.CollectionBudgets(1, 1, 1, 1024)).entries)

    def test_exact_file_and_total_budgets_allow_input_but_one_over_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/main/java/alternate"
            source.mkdir(parents=True)
            (source / "First.java").write_bytes(b"1234")
            (source / "Second.java").write_bytes(b"5678")
            exact = collect.CollectionBudgets(2, 4, 8, 1024)
            self.assertEqual(8, collect.selected_source_inputs(root, None, exact).total_bytes)
            for budgets in (collect.CollectionBudgets(1, 4, 8, 1024),
                            collect.CollectionBudgets(2, 3, 8, 1024),
                            collect.CollectionBudgets(2, 4, 7, 1024)):
                with self.subTest(budgets=budgets), self.assertRaises(ValueError):
                    collect.selected_source_inputs(root, None, budgets)

    def test_limit_is_bytes_including_multibyte_utf8_and_not_characters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/main/java/Example.java"
            source.parent.mkdir(parents=True)
            source.write_bytes("한".encode("utf-8"))
            self.assertEqual(3, collect.selected_source_inputs(
                root, None, collect.CollectionBudgets(1, 3, 3, 1024)).total_bytes)
            with self.assertRaises(ValueError):
                collect.selected_source_inputs(root, None, collect.CollectionBudgets(1, 2, 3, 1024))

    def test_bounded_read_accepts_equality_and_rejects_extra_byte(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "serialized.json"
            path.write_bytes(b"abcd")
            self.assertEqual(b"abcd", collect.read_limited(path, 4, "output"))
            with self.assertRaises(ValueError):
                collect.read_limited(path, 3, "output")

    def test_real_timeout_kills_and_reaps_exact_child(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        with self.assertRaises(TimeoutError):
            collect.wait_with_rss(process, time.monotonic() + 0.03)
        self.assertIsNotNone(process.returncode)
        with self.assertRaises(ChildProcessError):
            __import__("os").waitpid(process.pid, __import__("os").WNOHANG)

    def test_output_expansion_by_provenance_cannot_replace_previous_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/main/java/Example.java"
            source.parent.mkdir(parents=True)
            source.write_text("class Example {}", encoding="utf-8")
            java_home = root / "jdk"
            (java_home / "bin").mkdir(parents=True)
            (java_home / "bin/java").touch()
            output = root / "result.json"
            output.write_bytes(b"previous-result")

            class Process:
                returncode = 0
                def __init__(self, command):
                    self.command = command

            def finish(process, deadline):
                target = Path(process.command[process.command.index("--output") + 1])
                target.write_text(json.dumps({"metrics": {}, "provenance": {}}), encoding="utf-8")
                return 0, 1

            arguments = ["collect", "--source", str(root), "--output", str(output),
                         "--java-home", str(java_home), "--max-output-bytes", "200"]
            with patch.object(collect.sys, "argv", arguments), \
                    patch.object(collect, "compile_helper", return_value=root), \
                    patch.object(collect.subprocess, "Popen", side_effect=Process), \
                    patch.object(collect, "wait_with_rss", side_effect=finish), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(0, collect.main())
            self.assertEqual(b"previous-result", output.read_bytes())
            self.assertEqual([], list(root.glob(".jjamtong-service-index-*")))


if __name__ == "__main__":
    unittest.main()
