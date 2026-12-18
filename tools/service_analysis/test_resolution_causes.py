"""Resolution-cause contract for synthetic source snapshots only."""
import json
import os
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from . import collect as collector


REPO = Path(__file__).resolve().parents[2]
JAVA_HOME = Path(os.environ.get("JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"))


@unittest.skipUnless((JAVA_HOME / "bin" / "javac").is_file(), "An explicit JDK 21 installation is required")
class ResolutionCauseTests(unittest.TestCase):
    def collect(self, root, output, *extra):
        run = subprocess.run(
            [".local/storage-lab/venv/bin/python", "-m", "tools.service_analysis.collect",
             "--source", str(root), "--output", str(output), "--java-home", str(JAVA_HOME), *extra],
            cwd=REPO, text=True, capture_output=True, timeout=80,
        )
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        return json.loads(output.read_text(encoding="utf-8"))

    def test_reason_codes_are_safe_bounded_and_classpath_is_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            root = temp / "app"
            package = root / "app/src/main/java/sample"
            package.mkdir(parents=True)
            (package / "Calls.java").write_text('''package sample;
import dep.External;
class Calls {
  void privateStaticCaller() { privateStatic(); }
  private static void privateStatic() { }
  void overloadCaller() { overload("x"); overload(1); }
  private void overload(String value) { }
  private void overload(int value) { }
  void dependencyChain() { External.start().next(); }
  void deferred() { Runnable r = () -> privateStatic(); }
  void missingSymbol() { MissingType.call(); }
}
''', encoding="utf-8")
            # Duplicate source type is intentionally invalid Java, but it is a parser-only ambiguity fixture.
            for module in ("one", "two"):
                duplicate = root / module / "src/main/java/duplicate"
                duplicate.mkdir(parents=True)
                (duplicate / "Shared.java").write_text(
                    "package duplicate; public class Shared { public static void ping() {} }\n",
                    encoding="utf-8",
                )
            caller = root / "caller/src/main/java/duplicate"
            caller.mkdir(parents=True)
            (caller / "Caller.java").write_text(
                "package duplicate; class Caller { void ambiguous() { Shared.ping(); } }\n",
                encoding="utf-8",
            )
            dep_source = temp / "dependency-src/dep"
            dep_source.mkdir(parents=True)
            (dep_source / "External.java").write_text(
                "package dep; public class External { public static External start() { return null; } public External next() { return this; } }\n",
                encoding="utf-8",
            )
            classes = temp / "dependency-classes"
            classes.mkdir()
            subprocess.run([str(JAVA_HOME / "bin/javac"), "-d", str(classes), str(dep_source / "External.java")], check=True)
            # A real path separator is a valid filename character on POSIX.
            # Dependency input must transport it as one path, including spaces.
            jar = temp / ("dependency" + os.pathsep + "with space.jar")
            subprocess.run([str(JAVA_HOME / "bin/jar"), "--create", "--file", str(jar), "-C", str(classes), "."], check=True)

            source_only = self.collect(root, temp / "source-only.json")
            with_jar = self.collect(root, temp / "with-jar.json", "--classpath-jar", str(jar))

            by_name = {m["name"]: m["id"] for m in source_only["methods"]}
            calls = source_only["calls"]
            self.assertEqual({c["resolutionReason"] for c in calls}, {
                "SOURCE_DECLARATION", "UNRESOLVED_SYMBOL", "AMBIGUOUS_SOURCE_DECLARATION", "DEFERRED_LAMBDA",
            })
            self.assertEqual(
                [c["resolutionReason"] for c in calls if c["source"] == by_name["privateStaticCaller"]],
                ["SOURCE_DECLARATION"],
            )
            self.assertEqual(
                [c["resolutionReason"] for c in calls if c["source"] == by_name["overloadCaller"]],
                ["SOURCE_DECLARATION", "SOURCE_DECLARATION"],
            )
            self.assertEqual(
                [c["resolutionReason"] for c in calls if c["source"] == by_name["deferred"]],
                ["DEFERRED_LAMBDA"],
            )
            self.assertEqual(source_only["metrics"]["resolutionReasonCounts"], {
                "AMBIGUOUS_SOURCE_DECLARATION": 1, "DEFERRED_LAMBDA": 1,
                "SOURCE_DECLARATION": 3, "UNRESOLVED_SYMBOL": 3,
            })
            self.assertNotIn("classpathInputs", source_only["provenance"])
            chain_id = by_name["dependencyChain"]
            self.assertEqual(
                [c["resolutionReason"] for c in with_jar["calls"] if c["source"] == chain_id],
                ["EXTERNAL_DECLARATION", "EXTERNAL_DECLARATION"],
            )
            inputs = with_jar["provenance"]["classpathInputs"]
            self.assertEqual(len(inputs), 1)
            self.assertEqual(set(inputs[0]), {"kind", "sha256", "bytes"})
            self.assertEqual(inputs[0]["kind"], "explicit-jar")
            self.assertNotIn(str(jar), json.dumps(with_jar))
            for snapshot in (source_only, with_jar):
                provenance = snapshot["provenance"]
                self.assertEqual(len(provenance["classpathContentFingerprintSha256"]), 64)
                self.assertEqual(len(provenance["comparisonProvenanceFingerprintSha256"]), 64)
            self.assertNotEqual(source_only["provenance"]["classpathContentFingerprintSha256"],
                                with_jar["provenance"]["classpathContentFingerprintSha256"])

    def test_rejects_missing_or_oversized_explicit_jar_before_output_publish(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            root = temp / "app"
            package = root / "src/main/java/sample"
            package.mkdir(parents=True)
            (package / "Sample.java").write_text("package sample; class Sample {}\n", encoding="utf-8")
            output = temp / "snapshot.json"
            output.write_text('{"preserved":true}\n', encoding="utf-8")
            for jar in (temp / "missing.jar", temp / "too-large.jar"):
                if jar.name == "too-large.jar":
                    with jar.open("wb") as handle:
                        handle.truncate(32 * 1024 * 1024 + 1)
                run = subprocess.run(
                    [".local/storage-lab/venv/bin/python", "-m", "tools.service_analysis.collect",
                     "--source", str(root), "--output", str(output), "--java-home", str(JAVA_HOME),
                     "--classpath-jar", str(jar)],
                    cwd=REPO, text=True, capture_output=True, timeout=20,
                )
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(output.read_text(encoding="utf-8"), '{"preserved":true}\n')

    def test_changed_jar_after_java_exit_preserves_previous_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            package = temp / "app/src/main/java/sample"
            package.mkdir(parents=True)
            (package / "Sample.java").write_text("package sample; class Sample {}\n")
            jar = temp / "dependency.jar"
            with zipfile.ZipFile(jar, "w") as archive:
                archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n\n")
            output = temp / "snapshot.json"
            output.write_text('{"preserved":true}\n')
            wait = collector.wait_with_rss

            def change_after_exit(process, deadline):
                result = wait(process, deadline)
                self.assertEqual(0, result[0])
                jar.write_bytes(jar.read_bytes() + b"changed-after-analysis")
                return result

            args = ["collect", "--source", str(temp / "app"), "--output", str(output),
                    "--java-home", str(JAVA_HOME), "--classpath-jar", str(jar)]
            with patch.object(sys, "argv", args), patch.object(collector, "wait_with_rss", change_after_exit), \
                    contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(1, collector.main())
            self.assertEqual('{"preserved":true}\n', output.read_text())
            self.assertEqual([], list(temp.glob(".jjamtong-service-index-*")))


if __name__ == "__main__":
    unittest.main()
