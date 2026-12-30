"""Git provenance belongs to the original source tree, never the capture location."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from typing import Optional, Tuple
from unittest.mock import patch

from . import collect as collector


REPO = Path(__file__).resolve().parents[3]
PYTHON = Path(sys.executable)
JAVA_HOME = Path(os.environ.get(
    "JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"))


@unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "An explicit JDK 21 installation is required")
class SourceCaptureIdentityTests(unittest.TestCase):
    def git(self, root: Path, *arguments: str) -> str:
        return subprocess.check_output(("git", "-C", str(root), *arguments), text=True).strip()

    def git_repository(self, root: Path, remote: str) -> None:
        root.mkdir(parents=True)
        subprocess.run(("git", "init", "-q", str(root)), check=True)
        for key, value in (("user.email", "test@example.invalid"), ("user.name", "Test")):
            subprocess.run(("git", "-C", str(root), "config", key, value), check=True)
        subprocess.run(("git", "-C", str(root), "remote", "add", "origin", remote), check=True)

    def commit_source(self, root: Path) -> str:
        package = root / "module/src/main/java/sample"
        package.mkdir(parents=True)
        (package / "Api.java").write_text("package sample; class Api { void read() {} }\n", encoding="utf-8")
        subprocess.run(("git", "-C", str(root), "add", "."), check=True)
        subprocess.run(("git", "-C", str(root), "commit", "-qm", "source"), check=True)
        return self.git(root, "rev-parse", "HEAD")

    def collect(self, source: Path, output: Path) -> Tuple[subprocess.CompletedProcess, Optional[dict]]:
        run = subprocess.run(
            (str(PYTHON), "-m", "jjamtong.tools.service_analysis.collect", "--source", str(source),
             "--output", str(output), "--java-home", str(JAVA_HOME), "--deadline", "40"),
            cwd=REPO, text=True, capture_output=True, timeout=80,
        )
        return run, json.loads(output.read_text(encoding="utf-8")) if output.is_file() else None

    def test_origin_value_preserves_whitespace_and_utf8_in_both_collectors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "work"
            self.git_repository(source, "local.git")
            self.commit_source(source)
            for origin in ("local.git ", " 경로/원본.git", "local.git\n", "local.git\u00a0"):
                self.git(source, "config", "remote.origin.url", origin)
                with self.subTest(origin=origin, reader="launcher"):
                    self.assertEqual(origin, collector.git_identity(source).remote)
                with self.subTest(origin=origin, reader="snapshot"):
                    run, snapshot = self.collect(source, root / "output.json")
                    self.assertEqual(0, run.returncode, run.stderr[-1000:])
                    self.assertEqual(hashlib.sha256(origin.encode("utf-8")).hexdigest(),
                                     snapshot["provenance"]["repositoryFingerprintSha256"])

    def test_dirty_status_bytes_are_independent_of_origin_encoding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "work"
            origin = "원본.git "
            self.git_repository(source, origin)
            revision = self.commit_source(source)
            self.git(source, "config", "core.quotePath", "false")
            blob = self.git(source, "rev-parse", "HEAD:module/src/main/java/sample/Api.java")
            # An index-only entry avoids filesystem-specific filename conversions.
            self.git(source, "update-index", "--add", "--cacheinfo", "100644", blob, b"bad-\xff")
            status = subprocess.check_output(("git", "-C", str(source), "status", "--porcelain"))
            self.assertIn(b"bad-\xff", status)
            with self.subTest(reader="launcher"):
                self.assertEqual(collector.GitIdentity(revision, True, origin), collector.git_identity(source))
            run, snapshot = self.collect(source, root / "output.json")
            self.assertEqual(0, run.returncode, run.stderr[-1000:])
            self.assertTrue(snapshot["service"]["dirty"])
            self.assertEqual(revision, snapshot["service"]["revision"])
            self.assertEqual(hashlib.sha256(origin.encode()).hexdigest(),
                             snapshot["provenance"]["repositoryFingerprintSha256"])

    def test_original_git_identity_is_independent_of_each_output_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source = temp / "source-repository"
            self.git_repository(source, "https://source.example.invalid/actual.git")
            revision = self.commit_source(source)
            expected_fingerprint = hashlib.sha256(b"https://source.example.invalid/actual.git").hexdigest()
            snapshots = []
            for name, remote in (("first-output", "https://output.example.invalid/first.git"),
                                 ("moved-output", "https://output.example.invalid/second.git")):
                output_root = temp / name
                self.git_repository(output_root, remote)
                (output_root / "marker.txt").write_text(name, encoding="utf-8")
                subprocess.run(("git", "-C", str(output_root), "add", "."), check=True)
                subprocess.run(("git", "-C", str(output_root), "commit", "-qm", name), check=True)
                run, snapshot = self.collect(source, output_root / "nested/result.json")
                self.assertEqual(0, run.returncode, run.stderr[-2000:])
                assert snapshot is not None
                snapshots.append(snapshot)
            for snapshot in snapshots:
                self.assertEqual(revision, snapshot["service"]["revision"])
                self.assertFalse(snapshot["service"]["dirty"])
                self.assertEqual(expected_fingerprint, snapshot["provenance"]["repositoryFingerprintSha256"])

    def test_missing_git_is_unknown_and_dirty_not_a_git_error_string(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source = temp / "ungit-source"
            package = source / "src/main/java/sample"
            package.mkdir(parents=True)
            (package / "Api.java").write_text("package sample; class Api {}\n", encoding="utf-8")
            output_root = temp / "output-repository"
            self.git_repository(output_root, "https://output.example.invalid/outer.git")
            (output_root / "marker.txt").write_text("output", encoding="utf-8")
            subprocess.run(("git", "-C", str(output_root), "add", "."), check=True)
            subprocess.run(("git", "-C", str(output_root), "commit", "-qm", "output"), check=True)
            run, snapshot = self.collect(source, output_root / "nested/result.json")
            self.assertEqual(0, run.returncode, run.stderr[-2000:])
            assert snapshot is not None
            self.assertEqual("unknown", snapshot["service"]["revision"])
            self.assertTrue(snapshot["service"]["dirty"])
            self.assertEqual("", snapshot["provenance"]["repositoryFingerprintSha256"])

    def test_original_git_change_after_java_exits_preserves_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source = temp / "source-repository"
            self.git_repository(source, "https://source.example.invalid/actual.git")
            source_revision = self.commit_source(source)
            output = temp / "output/result.json"
            output.parent.mkdir(parents=True)
            output.write_text('{"preserved":true}\n', encoding="utf-8")
            original_wait = collector.wait_with_rss

            def change_source_after_java(process, deadline):
                result = original_wait(process, deadline)
                java = source / "module/src/main/java/sample/Api.java"
                java.write_text(java.read_text(encoding="utf-8") + "// changed after capture\n", encoding="utf-8")
                return result

            with patch.object(collector.sys, "argv", [
                "collect", "--source", str(source), "--output", str(output),
                "--java-home", str(JAVA_HOME), "--deadline", "40",
            ]), patch.object(collector, "wait_with_rss", change_source_after_java):
                self.assertEqual(1, collector.main())
            self.assertEqual('{"preserved":true}\n', output.read_text(encoding="utf-8"))
            self.assertEqual(source_revision, self.git(source, "rev-parse", "HEAD"))


if __name__ == "__main__":
    unittest.main()
