"""Ensure that shipping code works without the synthetic preview or other labs."""
import ast
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ProductLayoutTest(unittest.TestCase):
    def test_legacy_paths_point_to_the_same_sources(self):
        for old, new in (("trace_ingest", "collectors/trace_ingest"),
                         ("github_evidence_sync", "collectors/github_evidence_sync"),
                         ("evidence_store", "platform/evidence")):
            with self.subTest(old=old):
                self.assertTrue((ROOT / "tools" / old).samefile(ROOT / new))

    def test_production_does_not_import_experiments(self):
        aliases = {"tools/evidence_web/preview.py", "tools/evidence_web/preview_data.py"}
        for folder in ("tools", "platform", "collectors", "packages", "apps", "sdk", "analyzers"):
            for path in (ROOT / folder).rglob("*.py"):
                if path.name.startswith("test_") or path.relative_to(ROOT).as_posix() in aliases:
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
