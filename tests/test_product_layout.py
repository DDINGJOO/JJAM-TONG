"""Ensure that shipping code works without the synthetic preview or other labs."""
import ast
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
PRODUCT = ROOT / "jjamtong"


class ProductLayoutTest(unittest.TestCase):
    def test_legacy_paths_point_to_the_same_sources(self):
        for old, new in (("trace_ingest", "collectors/trace_ingest"),
                         ("github_evidence_sync", "collectors/github_evidence_sync"),
                         ("evidence_store", "platform/evidence")):
            for base in (ROOT, PRODUCT):
                with self.subTest(old=old, base=base):
                    self.assertTrue((base / "tools" / old).samefile(PRODUCT / new))
        for name in ("apps", "packages"):
            self.assertTrue((ROOT / name).samefile(PRODUCT / name))
        for name in ("platform", "collectors"):
            self.assertFalse((ROOT / name).exists())
            self.assertFalse((ROOT / name).is_symlink())

    def test_collector_launches_from_repository_and_product(self):
        for base in (ROOT, PRODUCT):
            with self.subTest(base=base):
                result = subprocess.run([sys.executable, "-E", "-m", "tools.github_evidence_sync", "--help"],
                                        capture_output=True, text=True, cwd=base)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("pull-gradle", result.stdout)

    def test_production_does_not_import_experiments(self):
        aliases = {PRODUCT / "tools/evidence_web/preview.py", PRODUCT / "tools/evidence_web/preview_data.py"}
        for folder in (ROOT / "tools", PRODUCT / "tools", PRODUCT / "platform", PRODUCT / "collectors",
                       PRODUCT / "packages", PRODUCT / "apps", PRODUCT / "sdk", PRODUCT / "analyzers"):
            self.assertTrue(folder.is_dir(), str(folder))
            for path in folder.rglob("*.py"):
                if folder == ROOT / "tools" and path.is_symlink():
                    continue
                if path.name.startswith("test_") or path in aliases:
                    continue
                for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                    if isinstance(node, ast.Import):
                        modules = [item.name for item in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        modules = [node.module or ""]
                    else:
                        continue
                    for name in modules:
                        self.assertNotEqual(name.split(".")[0], "experiments", str(path))

    def test_preview_entrypoints(self):
        from experiments.web_preview import create_server
        from tools.evidence_web.preview import create_server as legacy
        self.assertIs(legacy, create_server)
        for module in ("experiments.web_preview", "tools.evidence_web.preview"):
            result = subprocess.run([sys.executable, "-m", module, "--help"],
                                    capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--port", result.stdout)
