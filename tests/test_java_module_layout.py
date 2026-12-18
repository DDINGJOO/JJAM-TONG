"""Java SDK and analyzer entry points must work from outside the repository."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MODULES = {
    "libraries/evidence-contract-java": "sdk/java/evidence-contract",
    "libraries/otel-context-java": "sdk/java/otel-context",
    "tools/java-call-analysis": "analyzers/java",
}


class JavaModuleLayoutTest(unittest.TestCase):
    def test_legacy_commands(self):
        for legacy in MODULES:
            scripts = ["analyze.py", "verify.py"] if legacy.startswith("tools/") else ["build.py"]
            for script in scripts:
                with self.subTest(path=legacy, script=script):
                    help_text = subprocess.check_output(
                        [sys.executable, ROOT / legacy / script, "--help"], cwd=ROOT / "tests", text=True
                    )
                    self.assertIn("--java-home", help_text)

    def test_compatibility_paths_share_one_source_and_build_tree(self):
        for legacy, current in MODULES.items():
            with self.subTest(module=current):
                self.assertFalse((ROOT / current).is_symlink())
                self.assertTrue((ROOT / current).samefile(ROOT / legacy))
                self.assertTrue((ROOT / current / "src/main/java").is_dir())
                self.assertTrue((ROOT / current / "build.py").is_file())

    def test_pinned_analyzer_baselines_before_and_after_move(self):
        from experiments.analysis_memory import run

        for prefix in ("tools/java-call-analysis/", "analyzers/java/"):
            source = prefix + "src/main/java/example/Example.java"
            with self.subTest(prefix=prefix), TemporaryDirectory() as output, \
                    patch.object(run.subprocess, "check_output", side_effect=[
                        "abc123", source, b"package example; class Example {}"
                    ]) as git, patch.object(run.subprocess, "run"):
                run.compile_reference("HEAD", Path("jdk"), Path(output))
                self.assertIn(prefix + "src/main/java/", git.call_args_list[1].args[0])
                self.assertTrue((Path(output) / "reference-sources/example/Example.java").is_file())
