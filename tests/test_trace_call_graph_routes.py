"""Local comparison assets on the evidence workspace."""
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from jjamtong.tools.evidence_web.server import WorkspaceServer


class TraceGraphRoutes(unittest.TestCase):
    def test_only_static_assets(self):
        with WorkspaceServer(None, 0) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                for path, marker in [
                    ("/", 'href="/trace-call-graph"'),
                    ("/trace-call-graph", "connect-src 'none'"),
                    ("/trace-call-graph.js", "graphView.projectCalls"),
                    ("/graph-view.js", "projectGraph"),
                    ("/trace-call-graph.css", "#legend"),
                ]:
                    with urlopen(base + path, timeout=5) as response:
                        self.assertIn(marker, response.read().decode())
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + "/trace-call-graph?file=unused", timeout=5)
                self.assertIn(error.exception.code, (400, 404))
            finally:
                server.shutdown()
                thread.join()
