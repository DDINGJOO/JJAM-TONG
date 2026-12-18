"""Java SDK and analyzer entry points must work from outside the repository."""
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ANALYZER = ROOT / "jjamtong/analyzers/java"
SDK = ROOT / "jjamtong/sdk/java"


class JavaModuleLayoutTest(unittest.TestCase):
    def test_product_commands_from_outside_the_repository(self):
        with TemporaryDirectory() as directory:
            for script in (SDK / "evidence-contract/build.py", SDK / "otel-context/build.py",
                           ANALYZER / "analyze.py", ANALYZER / "verify.py"):
                with self.subTest(script=script):
                    help_text = subprocess.check_output(
                        [sys.executable, script, "--help"], cwd=directory, text=True
                    )
                    self.assertIn("--java-home", help_text)

    def test_java_sources_and_build_scripts_live_in_product_modules(self):
        for module in (SDK / "evidence-contract", SDK / "otel-context", ANALYZER):
            with self.subTest(module=module):
                self.assertFalse(module.is_symlink())
                self.assertTrue(any((module / "src/main/java").rglob("*.java")))
                self.assertTrue((module / "build.py").is_file())
        for alias in ("libraries/evidence-contract-java", "libraries/otel-context-java",
                      "tools/java-call-analysis", "jjamtong/tools/java-call-analysis"):
            self.assertFalse((ROOT / alias).exists() or (ROOT / alias).is_symlink(), alias)

    def test_analyzer_build_mounts_repository_and_targets_product_pom(self):
        build = runpy.run_path(str(ANALYZER / "build.py"))
        with patch.object(subprocess, "run", side_effect=StopIteration) as run:
            with self.assertRaises(StopIteration):
                build["main"]()
            command = run.call_args.args[0]
            self.assertEqual(f"{ROOT}:/workspace", command[command.index("-v") + 1])
            self.assertEqual("jjamtong/analyzers/java/pom.xml", command[command.index("-f") + 1])

    def test_pinned_analyzer_baselines_before_and_after_move(self):
        from experiments.analysis_memory import run

        for prefix in ("tools/java-call-analysis/", "analyzers/java/", "jjamtong/analyzers/java/"):
            source = prefix + "src/main/java/example/Example.java"
            with self.subTest(prefix=prefix), TemporaryDirectory() as output, \
                    patch.object(run.subprocess, "check_output", side_effect=[
                        "abc123", source, b"package example; class Example {}"
                    ]) as git, patch.object(run.subprocess, "run"):
                run.compile_reference("HEAD", Path("jdk"), Path(output))
                self.assertIn(prefix + "src/main/java/", git.call_args_list[1].args[0])
                self.assertTrue((Path(output) / "reference-sources/example/Example.java").is_file())
