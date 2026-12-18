"""Run the real source-workbench CLI: custom assets, not the graph-store server defaults."""
import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
import urllib.request

from .test_workspace import fixture


class StaticEntrypointTest(unittest.TestCase):
    def test_cli_serves_private_projection_dependency_before_workbench_code(self):
        with tempfile.TemporaryDirectory() as folder:
            snapshot = Path(folder) / "source.json"
            snapshot.write_text(json.dumps(fixture()))
            process = subprocess.Popen([sys.executable, "-u", "-m", "jjamtong.tools.service_analysis",
                "--snapshot", str(snapshot), "--port", "0"], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True)
            try:
                ready, _, _ = select.select([process.stdout], [], [], 10)
                self.assertTrue(ready, "source-workbench CLI did not announce a loopback URL")
                announcement = process.stdout.readline().strip()
                self.assertTrue(announcement.startswith("Source analysis: http://127.0.0.1:"), announcement)
                url = announcement.split("Source analysis: ", 1)[1]
                with urllib.request.urlopen(url, timeout=3) as response:
                    html = response.read().decode()
                self.assertLess(html.index('src="/graph-view.js"'), html.index('src="/service.js"'))
                with urllib.request.urlopen(url.replace("/service-analysis", "/graph-view.js"), timeout=3) as response:
                    self.assertEqual(200, response.status)
                    self.assertEqual("text/javascript", response.headers.get_content_type())
                    self.assertIn(b"JjamGraphView", response.read())
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                process.stdout.close()
                process.stderr.close()


if __name__ == "__main__":
    unittest.main()
