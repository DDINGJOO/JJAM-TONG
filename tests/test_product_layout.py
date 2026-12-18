"""Keep product imports and launch commands independent of repository aliases."""
import ast
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
PRODUCT = ROOT / "jjamtong"


class ProductLayoutTest(unittest.TestCase):
    def test_product_trees_have_no_compatibility_links_or_launchers(self):
        for name in ("tools", "platform", "collectors", "packages", "apps", "sdk", "analyzers"):
            self.assertTrue((PRODUCT / name).is_dir(), name)
        for tree in (PRODUCT, ROOT / "tools", ROOT / "libraries"):
            self.assertFalse(tree.is_symlink(), str(tree))
            links = [str(p.relative_to(ROOT)) for p in tree.rglob("*") if p.is_symlink()]
            self.assertEqual(links, [])
        for name in ("apps", "packages", "platform", "collectors", "sdk", "analyzers",
                     "jjamtong/tools/evidence_web/preview.py", "jjamtong/tools/evidence_web/preview_data.py",
                     "jjamtong/tools/evidence_web/__main__.py"):
            path = ROOT / name
            self.assertFalse(path.exists() or path.is_symlink(), name)

    def assert_help(self, module, expected):
        result = subprocess.run([sys.executable, "-E", "-m", module, "--help"],
                                capture_output=True, text=True, cwd=ROOT, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(expected, result.stdout)

    def test_repository_entrypoints(self):
        for module, expected in (("jjamtong.collectors.github_evidence_sync", "pull-gradle"),
                                 ("jjamtong.tools.build_inventory", "discover"),
                                 ("experiments.web_preview", "--port")):
            with self.subTest(module=module):
                self.assert_help(module, expected)

    @unittest.skipUnless(find_spec("psycopg"), "Web and database CLIs require Psycopg")
    def test_web_and_storage_entrypoints(self):
        self.assert_help("jjamtong.apps.web", "--tenant")
        self.assert_help("jjamtong.platform.evidence", "init")

    def test_dashboard_import_does_not_require_local_automation_or_labs(self):
        result = subprocess.run(
            [sys.executable, "-E", "-c",
             "import sys\n"
             "sys.modules['tools'] = sys.modules['experiments'] = None\n"
             "import jjamtong.tools.evidence_web.unified\n"],
            capture_output=True, text=True, cwd=ROOT, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_production_imports_use_product_namespace_and_exclude_experiments(self):
        legacy = ("tools", "apps", "packages", "collectors", "platform.evidence",
                  "jjamtong.tools.evidence_store", "jjamtong.tools.github_evidence_sync",
                  "jjamtong.tools.trace_ingest")
        violations = []
        for base in (PRODUCT, ROOT / "tools"):
            forbidden = ("experiments", *legacy) if base == PRODUCT else ("experiments",)
            for path in base.rglob("*.py"):
                if path.name.startswith("test_") or path.is_symlink():
                    continue
                for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                    if isinstance(node, ast.Import):
                        modules = [item.name for item in node.names]
                    elif isinstance(node, ast.ImportFrom) and not node.level:
                        modules = [f"{node.module}.{item.name}" for item in node.names]
                    else:
                        continue
                    for name in modules:
                        # The local dashboard reads repository automation status on demand.
                        if (path == PRODUCT / "tools/evidence_web/unified.py"
                                and (name == "tools.issue_cycle_status" or name.startswith("tools.issue_cycle_status."))):
                            continue
                        if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden):
                            violations.append(f"{path.relative_to(ROOT)}:{node.lineno} imports {name}")
        if violations:
            self.fail("\n".join(violations[:10]))
