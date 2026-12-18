"""Exercise the real HTTP consumer against only the bundled synthetic example."""
from http.client import HTTPConnection
import json
import threading
import unittest
from urllib.parse import urlencode

from tools.evidence_web.preview import create_server


class PreviewHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(0)
        cls.addClassCleanup(cls.server.server_close)
        thread = threading.Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 2)
        cls.addClassCleanup(cls.server.shutdown)

    def query(self, route, params=None, expected=200, method="GET"):
        connection = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.request(method, "/api/" + route + "?" + urlencode(params or {}))
            response = connection.getresponse()
            self.assertEqual(response.getheader("X-JJAM-TONG-Evidence-Mode"), "synthetic-preview")
            body = json.loads(response.read())
            self.assertEqual(response.status, expected, body)
            return body
        finally:
            connection.close()

    def test_read_only_synthetic_source(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        context = self.query("context")
        self.assertEqual(context["mode"], "synthetic-preview")
        self.assertEqual(context["traceSource"], "synthetic-sample")
        self.assertEqual(self.query("traces")["source"], context["traceSource"])
        self.query("context", method="POST", expected=405)
        self.query("snapshots", {"tenant": "other"}, expected=400)

    def test_follow_trace_across_builds_using_only_listed_identifiers(self):
        b, a = [row["ref"] for row in self.query("snapshots")["snapshots"]]
        self.assertEqual([b["run_id"], a["run_id"]], ["preview-b", "preview-a"])
        selection = {key: b[key] for key in ("run_id", "index_sha256")}
        methods = dict(selection, analyzer="wala")
        self.assertEqual(self.query("methods", dict(methods, q="absent"))["total"], 0)
        entry, = self.query("methods", dict(methods, q="create"))["methods"]
        query = dict(methods, **dict(zip(("module", "class", "name", "descriptor"), entry)))
        graph = self.query("graph", query)
        self.assertEqual(len(graph["calls"]), 3)
        links = self.query("method-traces", query)
        self.assertEqual(links["source"], "synthetic-sample")
        trace_id = links["traces"][0]["traceId"]
        detail = self.query("trace", dict(selection, trace_id=trace_id))
        self.assertEqual((detail["status"], len(detail["spans"])), ("OBSERVED", 3))
        older = dict(selection, run_id=a["run_id"])
        self.assertEqual(self.query("snapshot", older, 409)["error"], "VERSION_MISMATCH")
        older["index_sha256"] = a["index_sha256"]
        mismatch = self.query("trace", dict(older, trace_id=trace_id))
        self.assertEqual(mismatch["status"], "MISMATCH")
        self.assertFalse(mismatch.get("spans"))
        self.query("snapshot", dict(selection, run_id="absent"), 404)
