"""Launcher budget contracts that do not need the Java compiler or enterprise fixtures."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import collect as collector


class _Process:
    pid = 1
    returncode = None

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class CollectionBudgetTests(unittest.TestCase):
    def _source(self, root: Path, relative: str, text: str = "class Sample {}\n") -> Path:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _main(self, *arguments: str) -> tuple[int, str]:
        stderr = io.StringIO()
        with patch.object(collector.sys, "argv", ["collect", *arguments]), contextlib.redirect_stderr(stderr):
            return collector.main(), stderr.getvalue()

    def _java_home(self, root: Path) -> Path:
        java_home = root / "test-jdk"
        (java_home / "bin").mkdir(parents=True)
        (java_home / "bin/java").touch()
        return java_home

    def test_defaults_are_explicit_and_positive(self):
        self.assertEqual(20_000, collector.DEFAULT_MAX_SOURCE_FILES)
        self.assertEqual(10 * 1024 * 1024, collector.DEFAULT_MAX_SOURCE_FILE_BYTES)
        self.assertEqual(128 * 1024 * 1024, collector.DEFAULT_MAX_SOURCE_BYTES)
        self.assertEqual(64 * 1024 * 1024, collector.DEFAULT_MAX_OUTPUT_BYTES)

    def test_source_budgets_accept_exact_limits_and_reject_one_over(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            self._source(root, "src/main/java/example/One.java", "aa")
            self._source(root, "src/main/java/example/Two.java", "bb")
            exact = collector.CollectionBudgets(2, 2, 4, 1)
            manifest = collector.selected_source_inputs(root, None, exact)
            self.assertEqual(2, len(manifest.entries))
            self.assertEqual(4, manifest.total_bytes)
            self._source(root, "src/main/java/example/Three.java", "cc")
            with self.assertRaisesRegex(ValueError, "file count"):
                collector.selected_source_inputs(root, None, collector.CollectionBudgets(2, 2, 6, 1))
            with self.assertRaisesRegex(ValueError, "file bytes"):
                collector.selected_source_inputs(root, None, collector.CollectionBudgets(3, 1, 6, 1))
            with self.assertRaisesRegex(ValueError, "source bytes"):
                collector.selected_source_inputs(root, None, collector.CollectionBudgets(3, 2, 5, 1))

    def test_preflight_rejects_one_byte_over_source_budget_without_compiler_or_jvm(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            self._source(root, "src/main/java/example/TooBig.java", "x" * 11)
            java_home = self._java_home(Path(directory))
            output = Path(directory) / "snapshot.json"
            output.write_text('{"preserved":true}\n', encoding="utf-8")
            with patch.object(collector, "compile_helper") as compile_helper, \
                    patch.object(collector.subprocess, "Popen") as popen:
                result, stderr = self._main("--source", str(root), "--output", str(output),
                                            "--java-home", str(java_home), "--max-source-file-bytes", "10")
            self.assertEqual(1, result)
            self.assertIn("source file bytes exceeds configured budget", stderr)
            compile_helper.assert_not_called()
            popen.assert_not_called()
            self.assertEqual('{"preserved":true}\n', output.read_text(encoding="utf-8"))

    def test_selected_inputs_match_custom_multi_module_roots_and_skip_unselected_or_excluded_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            self._source(root, "one/code/a/One.java")
            self._source(root, "two/code/b/Two.java")
            self._source(root, "unselected/src/main/java/c/Unselected.java")
            self._source(root, "one/code/build/generated/Skipped.java")
            layout_path = root / "layout.json"
            layout_path.write_text(json.dumps({"schema": "jjamtong.source-layout.v1", "modules": [
                {"id": "one", "sourceRoots": ["one/code"]},
                {"id": "two", "sourceRoots": ["two/code"]},
            ]}), encoding="utf-8")
            layout = collector.module_layout(layout_path, root)
            manifest = collector.selected_source_inputs(root, layout, collector.CollectionBudgets.defaults())
            self.assertEqual(["one/code/a/One.java", "two/code/b/Two.java"], [entry.relative for entry in manifest.entries])
            linked = root / "one/code/a/Linked.java"
            linked.symlink_to(root / "two/code/b/Two.java")
            with self.assertRaisesRegex(ValueError, "selected source symlink"):
                collector.selected_source_inputs(root, layout, collector.CollectionBudgets.defaults())

    def test_output_crossing_budget_after_launcher_metadata_preserves_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            self._source(root, "src/main/java/example/Sample.java")
            java_home = self._java_home(Path(directory))
            output = Path(directory) / "snapshot.json"
            output.write_text('{"preserved":true}\n', encoding="utf-8")

            def write_large_output(process, _deadline):
                temporary = Path(process.command[process.command.index("--output") + 1])
                temporary.write_text('{"metrics":{},"provenance":{},"padding":"' + ("x" * 40) + '"}', encoding="utf-8")
                return 0, 1

            def make_process(command):
                process = _Process()
                process.command = command
                return process

            with patch.object(collector, "compile_helper", return_value=root), \
                    patch.object(collector.subprocess, "Popen", side_effect=make_process), \
                    patch.object(collector, "wait_with_rss", side_effect=write_large_output):
                result, stderr = self._main("--source", str(root), "--output", str(output),
                                            "--java-home", str(java_home), "--max-output-bytes", "300")
            self.assertEqual(1, result)
            self.assertIn("serialized output bytes exceeds configured budget", stderr)
            self.assertEqual('{"preserved":true}\n', output.read_text(encoding="utf-8"))
            self.assertEqual([], list(Path(directory).glob(".jjamtong-service-index-*")))

    def test_timeout_preserves_previous_output_and_cleans_temporary_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            self._source(root, "src/main/java/example/Sample.java")
            java_home = self._java_home(Path(directory))
            output = Path(directory) / "snapshot.json"
            output.write_text('{"preserved":true}\n', encoding="utf-8")
            process = _Process()
            with patch.object(collector, "compile_helper", return_value=root), \
                    patch.object(collector.subprocess, "Popen", return_value=process), \
                    patch.object(collector, "wait_with_rss", side_effect=TimeoutError):
                result, stderr = self._main("--source", str(root), "--output", str(output), "--java-home", str(java_home))
            self.assertEqual(124, result)
            self.assertIn("timed out", stderr)
            self.assertEqual(-9, process.returncode)
            self.assertEqual('{"preserved":true}\n', output.read_text(encoding="utf-8"))
            self.assertEqual([], list(Path(directory).glob(".jjamtong-service-index-*")))

    def test_private_capture_keeps_analyzed_input_stable_when_source_changes_during_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            source = self._source(root, "src/main/java/example/Sample.java")
            java_home = self._java_home(Path(directory))
            output = Path(directory) / "snapshot.json"
            output.write_text('{"preserved":true}\n', encoding="utf-8")

            def write_and_change(process, _deadline):
                temporary = Path(process.command[process.command.index("--output") + 1])
                temporary.write_text('{"metrics":{},"provenance":{}}', encoding="utf-8")
                captured = Path(process.command[process.command.index("--source") + 1])
                self.assertEqual("class Sample {}\n", (captured / "src/main/java/example/Sample.java").read_text())
                source.write_text("class Changed {}\n", encoding="utf-8")
                return 0, 1

            def make_process(command):
                process = _Process()
                process.command = command
                return process

            with patch.object(collector, "compile_helper", return_value=root), \
                    patch.object(collector.subprocess, "Popen", side_effect=make_process), \
                    patch.object(collector, "wait_with_rss", side_effect=write_and_change):
                result, stderr = self._main("--source", str(root), "--output", str(output),
                                            "--java-home", str(java_home), "--max-source-files", "7")
            self.assertEqual(0, result, stderr)
            payload = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual("PRIVATE_STAGED_SELECTED_JAVA_V1", payload["provenance"]["inputCapture"]["mode"])
            self.assertEqual(1, payload["provenance"]["inputCapture"]["entryCount"])
            self.assertEqual("class Changed {}\n", source.read_text(encoding="utf-8"))
            self.assertEqual([], list(Path(directory).glob(".jjamtong-service-input-*")))

    def test_published_capture_fingerprint_changes_for_same_size_source_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            source = self._source(root, "src/main/java/example/Sample.java", "class First {}\n")
            java_home = self._java_home(Path(directory))

            expected_fingerprints = []

            def write_payload(process, _deadline):
                temporary = Path(process.command[process.command.index("--output") + 1])
                captured = Path(process.command[process.command.index("--source") + 1])
                expected = collector.selected_source_inputs(
                    captured, None, collector.CollectionBudgets.defaults())
                expected_fingerprints.append(expected.fingerprint())
                temporary.write_text('{"metrics":{},"provenance":{}}', encoding="utf-8")
                return 0, 1

            def make_process(command):
                process = _Process()
                process.command = command
                return process

            snapshots = []
            with patch.object(collector, "compile_helper", return_value=root), \
                    patch.object(collector.subprocess, "Popen", side_effect=make_process), \
                    patch.object(collector, "wait_with_rss", side_effect=write_payload):
                for index, contents in enumerate(("class First {}\n", "class Other {}\n")):
                    source.write_text(contents, encoding="utf-8")
                    output = Path(directory) / f"snapshot-{index}.json"
                    result, stderr = self._main("--source", str(root), "--output", str(output),
                                                "--java-home", str(java_home))
                    self.assertEqual(0, result, stderr)
                    snapshots.append(json.loads(output.read_text(encoding="utf-8")))
            first, second = (snapshot["provenance"]["inputCapture"] for snapshot in snapshots)
            self.assertEqual("SHA-256", first["digestAlgorithm"])
            self.assertEqual("SHA-256", second["digestAlgorithm"])
            self.assertEqual(len("class First {}\n"), first["totalBytes"])
            self.assertEqual(first["totalBytes"], second["totalBytes"])
            self.assertEqual(expected_fingerprints, [first["manifestSha256"], second["manifestSha256"]])
            self.assertNotEqual(first["manifestSha256"], second["manifestSha256"])

    def test_configured_budgets_are_published_and_change_comparison_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            self._source(root, "src/main/java/example/Sample.java")
            java_home = self._java_home(Path(directory))

            def write_payload(process, _deadline):
                temporary = Path(process.command[process.command.index("--output") + 1])
                temporary.write_text('{"metrics":{},"provenance":{}}', encoding="utf-8")
                return 0, 1

            def make_process(command):
                process = _Process()
                process.command = command
                return process

            snapshots = []
            with patch.object(collector, "compile_helper", return_value=root), \
                    patch.object(collector.subprocess, "Popen", side_effect=make_process), \
                    patch.object(collector, "wait_with_rss", side_effect=write_payload):
                for maximum in (7, 8):
                    output = Path(directory) / f"snapshot-{maximum}.json"
                    result, stderr = self._main("--source", str(root), "--output", str(output),
                                                "--java-home", str(java_home), "--max-source-files", str(maximum))
                    self.assertEqual(0, result, stderr)
                    snapshots.append(json.loads(output.read_text(encoding="utf-8")))
            self.assertEqual(7, snapshots[0]["provenance"]["collectionBudgets"]["maxSelectedSourceFiles"])
            self.assertNotEqual(snapshots[0]["provenance"]["comparisonProvenanceFingerprintSha256"],
                                snapshots[1]["provenance"]["comparisonProvenanceFingerprintSha256"])


if __name__ == "__main__":
    unittest.main()
