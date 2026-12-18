"""The shared HTTP and query layers can run without a PostgreSQL driver."""
from pathlib import Path
import subprocess
import sys
import unittest


class WorkspaceImportTests(unittest.TestCase):
    def test_only_sql_workspace_requires_postgres(self):
        # Ignore site-packages and PYTHONPATH even when the test runner has the driver.
        script = """
import sys
from jjamtong.tools.evidence_web.server import WorkspaceServer
from jjamtong.tools.evidence_web.service import EvidenceWorkspace

workspace = EvidenceWorkspace(object(), "local", catalog=object())
assert workspace.context({})["traceSource"] == "not-configured"
with WorkspaceServer(workspace, 0):
    assert "psycopg" not in sys.modules
    assert "jjamtong.platform.evidence.postgres" not in sys.modules
try:
    EvidenceWorkspace(object(), "local").snapshots({})
except ModuleNotFoundError as exc:
    assert exc.name == "psycopg"
else:
    raise AssertionError("SQL queries must not silently switch stores")
"""
        subprocess.run([sys.executable, "-E", "-B", "-S", "-c", script],
                       cwd=Path(__file__).resolve().parents[1], check=True, timeout=10)
