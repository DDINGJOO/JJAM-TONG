"""Consumer scenarios for API-first exploration, privacy filters and graph bounds."""
import http.client
from io import BytesIO
import json
from pathlib import Path
import re
from queue import Empty, Queue
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from urllib.parse import urlsplit
from urllib.request import urlopen

from tools.evidence_web.server import Handler, QUERY_CONTRACT_HEADER, WorkspaceServer
from .__main__ import QUERY_CONTRACT
from .workspace import SourceWorkspace


def fixture():
    def method(mid, name, visibility="public", kind="method", noise=()):
        return {"id": mid, "module": "web", "className": "sample.Board", "name": name,
                "signature": name + "()", "path": "web/src/main/java/sample/Board.java", "line": 2,
                "kind": kind, "visibility": visibility, "abstract": False, "static": False,
                "noiseReasons": list(noise)}
    return {"schema": "jjamtong.service-source.v1",
            "service": {"name": "Synthetic board", "revision": "a" * 40, "dirty": False,
                        "sourceSha256": "b" * 64, "capturedAt": "2026-11-14T00:00:00Z",
                        "scope": "SOURCE_DECLARATIONS", "runtime": "not-collected", "artifact": "not-linked"},
            "metrics": {"sourceFiles": 1, "parsedFiles": 1, "failedFiles": 0, "methodCount": 6,
                        "routeCount": 2, "edgeCount": 3, "unresolvedCallCount": 0, "abstractDeclarations": 0,
                        "analysisSeconds": 0.1, "maxRssBytes": 1000},
            "modules": [{"id": "web", "name": "web", "sourceFiles": 1, "methods": 6, "routes": 2}],
            "limitations": [],
            "methods": [method("handler", "create"), method("private", "validate", "private"),
                        method("repo", "save"), method("init", "<init>", kind="constructor"),
                        method("single", "health"), method("island", "helper")],
            "endpoints": [{"id": "route", "module": "web", "httpMethod": "POST", "path": "/posts",
                           "controller": "sample.Board", "handlerId": "handler", "resolution": "literal",
                           "source": {"path": "web/src/main/java/sample/Board.java", "line": 2}, "notes": []},
                          {"id": "health", "module": "web", "httpMethod": "GET", "path": "/health",
                           "controller": "sample.Board", "handlerId": "single", "resolution": "literal",
                           "source": {"path": "web/src/main/java/sample/Board.java", "line": 2}, "notes": []}],
            "edges": [{"source": "handler", "target": "private", "kind": "source-resolved",
                       "sites": [{"line": 7, "conditions": [{"kind": "if", "expression": "allowed", "branch": "then"}]}]},
                      {"source": "private", "target": "repo", "kind": "source-resolved", "sites": []},
                      {"source": "repo", "target": "private", "kind": "source-resolved", "sites": []}],
            "diagnostics": {}}


class SourceWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "snapshot.json"
        self.path.write_text(json.dumps(fixture()))
        self.workspace = SourceWorkspace(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_api_entry_points_include_singleton_and_server_search(self):
        result = self.workspace.endpoints({"q": "/HEALTH"})
        self.assertEqual([r["handlerId"] for r in result["items"]], ["single"])
        graph = self.workspace.graph({"method_id": "single"})
        self.assertEqual(graph["edges"], [])
        self.assertEqual([m["id"] for m in graph["methods"]], ["single"])

    def test_private_filter_is_reversible_and_never_changes_edges(self):
        visible = self.workspace.methods({"include_private": "false"})
        self.assertNotIn("private", [m["id"] for m in visible["items"]])
        all_methods = self.workspace.methods({"focus": "all", "include_private": "true"})
        self.assertEqual(all_methods["total"], 6)
        graph = self.workspace.graph({"method_id": "handler"})
        self.assertEqual({(e["source"], e["target"]) for e in graph["edges"]},
                         {("handler", "private"), ("private", "repo"), ("repo", "private")})
        self.assertEqual(graph["edges"][0]["sites"][0]["conditions"][0]["expression"], "allowed")

    def test_default_focus_suppresses_noise_but_not_singleton_routes(self):
        result = self.workspace.methods({})
        ids = {m["id"] for m in result["items"]}
        self.assertTrue({"handler", "private", "repo", "single"} <= ids)
        self.assertFalse({"init", "island"} & ids)
        self.assertEqual(result["hiddenCount"], 2)

    def test_bounds_cycles_paging_and_no_silent_unknown_identity(self):
        graph = self.workspace.graph({"method_id": "handler", "nodes": "2"})
        self.assertEqual(graph["counts"]["nodes"], 2)
        self.assertEqual(graph["reasons"][0]["code"], "DISPLAY_LIMIT")
        self.assertEqual(self.workspace.endpoints({"limit": "1"})["hasMore"], True)
        with self.assertRaises(KeyError):
            self.workspace.graph({"method_id": "missing"})
        for params in ({"depth": "-1"}, {"nodes": "201"}, {"edges": "0"}, {"depth": "１２"}):
            with self.assertRaises(ValueError):
                self.workspace.graph(dict(params, method_id="handler"))

    def test_snapshot_rejects_duplicate_or_dangling_identity(self):
        for invalid in ("duplicate", "dangling"):
            data = fixture()
            if invalid == "duplicate":
                data["methods"].append(data["methods"][0])
            else:
                data["edges"][0]["target"] = "absent"
            self.path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                SourceWorkspace(self.path)

    def test_http_scope_origin_assets_readonly_and_invalid_query(self):
        with WorkspaceServer(self.workspace, 0,
                             assets={"/service-analysis": ("service.html", "text/html; charset=utf-8"),
                                     "/demo": ("demo.html", "text/html; charset=utf-8")},
                             routes={"/api/service/summary": "summary", "/api/service/methods": "methods"},
                             inline_styles=("/service-analysis",)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def request(path, method="GET", headers=None):
                    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    connection.request(method, path, headers=headers or {})
                    response = connection.getresponse()
                    body, status, result_headers = response.read(), response.status, dict(response.getheaders())
                    connection.close()
                    return status, body, result_headers
                status, body, headers = request("/service-analysis")
                self.assertEqual(status, 200)
                self.assertIn(b"service.js", body)
                demo_links = [urlsplit(href) for href in re.findall(r'href="(/demo[^"]*)"', body.decode("utf-8"))]
                for link in demo_links:
                    self.assertEqual(request(link._replace(fragment="").geturl())[0], 200, link.geturl())
                self.assertCountEqual(
                    [link.fragment for link in demo_links if link.fragment],
                    ["overview", "infra", "sre"] * 2,
                )
                self.assertEqual(request("/demo?from=service-infrastructure")[0], 404)
                self.assertEqual(request("/service-analysis?from=service-overview")[0], 404)
                self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
                self.assertIn("'unsafe-inline'", headers["Content-Security-Policy"])
                self.assertEqual(request("/api/service/summary")[0], 200)
                self.assertEqual(request("/api/service/summary", headers={"Host": "attacker.invalid"})[0], 403)
                self.assertEqual(request("/api/service/summary", headers={"Origin": "https://attacker.invalid"})[0], 403)
                self.assertEqual(request("/api/service/methods?limit=1&limit=2")[0], 400)
                self.assertEqual(request("/../../secret")[0], 404)
                self.assertEqual(request("/api/service/summary", "POST")[0], 405)
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def test_query_contract_distinguishes_old_assets_and_agent_evidence_states(self):
        class Connection:
            def __init__(self, request):
                self.request = request
                self.output = BytesIO()

            def makefile(self, *_args):
                return BytesIO(self.request)

            def settimeout(self, _timeout):
                pass

            def sendall(self, data):
                self.output.write(data)

        def request(workspace, query, headers=(), contract=QUERY_CONTRACT):
            wire = ("GET /api/service/methods" + query + " HTTP/1.0\r\nHost: localhost:8111\r\n"
                    + "".join(f"{key}: {value}\r\n" for key, value in headers) + "\r\n")
            connection = Connection(wire.encode("ascii"))
            server = SimpleNamespace(workspace=workspace, query_contract=contract, assets={},
                                     routes={"/api/service/methods": "methods"},
                                     authorities={"localhost:8111"})
            Handler(connection, ("127.0.0.1", 40000), server)
            response = http.client.HTTPResponse(Connection(connection.output.getvalue()))
            response.begin()
            return response.status, response.getheader(QUERY_CONTRACT_HEADER), json.loads(response.read())

        archive = fixture()
        archive["service"]["name"] = "Synthetic archive"
        archive["metrics"]["failedFiles"] = 1
        archive["modules"] = [{"id": "warehouse/loaders"}, {"id": "jobs/accounting"}]
        for index, method in enumerate(archive["methods"]):
            module = archive["modules"][index % 2]["id"]
            method.update(module=module, className="cairn.Archive", path=f"components/{module}/Archive.java")
        self.path.write_text(json.dumps(archive))
        cases = [(self.workspace, "web", "NO_RECORDED_FAILURES"),
                 (SourceWorkspace(self.path), "warehouse/loaders", "PARTIAL")]
        browser = [("Sec-Fetch-Dest", "empty")]
        current = [(QUERY_CONTRACT_HEADER, QUERY_CONTRACT)]
        old = [(QUERY_CONTRACT_HEADER, "jjamtong.service-query.v0")]
        unknown = [(QUERY_CONTRACT_HEADER, "unknown")]
        for workspace, module, parse_status in cases:
            with self.subTest(module=module):
                query = "?module=" + module + "&q=no_such_declaration"
                for headers, reason in [(browser, "missing"), (old, "unsupported"),
                                        (unknown, "unsupported"), (current * 2, "unsupported")]:
                    status, advertised, body = request(workspace, query + "&match=unrecognized", headers)
                    self.assertEqual((status, advertised), (409, QUERY_CONTRACT))
                    self.assertEqual(body["error"], "QUERY_CONTRACT_MISMATCH")
                    self.assertEqual(body["serverContract"], QUERY_CONTRACT)
                    self.assertEqual(body["reason"], reason)
                    self.assertNotIn("items", body)
                for headers in ([], browser + current):
                    status, advertised, body = request(workspace, query, headers)
                    self.assertEqual((status, advertised), (200, QUERY_CONTRACT))
                    self.assertEqual(body["matchStatus"], "NO_COLLECTED_MATCH")
                    self.assertEqual(body["snapshot"]["parseStatus"], parse_status)
                    self.assertEqual(body["snapshot"]["service"]["runtime"], "not-collected")
                status, advertised, body = request(workspace, query + "&match=unrecognized", current)
                self.assertEqual((status, advertised, body["error"]), (400, QUERY_CONTRACT, "INVALID_QUERY"))
                status, advertised, body = request(workspace, query + "&match=unrecognized", current, contract=None)
                self.assertEqual((status, advertised, body["error"]), (400, None, "INVALID_QUERY"))

    def test_source_cli_serves_graph_helper_and_demo_stylesheet(self):
        command = [sys.executable, "-m", "tools.service_analysis",
                   "--snapshot", str(self.path), "--port", "0"]
        with subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            ready = Queue()
            reader = threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True)
            reader.start()
            try:
                try:
                    line = ready.get(timeout=5).strip()
                except Empty:
                    self.fail("Source CLI startup timed out")
                self.assertTrue(line.startswith("Source analysis: "), line)
                service_url = line.removeprefix("Source analysis: ")
                origin = service_url.removesuffix("/service-analysis")
                with urlopen(service_url, timeout=3) as response:
                    html = response.read()
                    self.assertIn(b'<script src="/graph-view.js">', html)
                    self.assertLess(html.index(b'"/graph-view.js"'), html.index(b'"/service.js"'))
                with urlopen(origin + "/graph-view.js", timeout=3) as response:
                    self.assertEqual(response.headers.get_content_type(), "text/javascript")
                    self.assertIn(b"projectGraph", response.read())
                with urlopen(origin + "/service.js", timeout=3) as response:
                    self.assertEqual(response.headers[QUERY_CONTRACT_HEADER], QUERY_CONTRACT)
                    self.assertIn(QUERY_CONTRACT.encode("ascii"), response.read())
                with urlopen(origin + "/api/service/summary", timeout=3) as response:
                    self.assertEqual(response.headers[QUERY_CONTRACT_HEADER], QUERY_CONTRACT)
                with urlopen(origin + "/demo", timeout=3) as response:
                    self.assertIn(b'href="/app.css"', response.read())
                with urlopen(origin + "/app.css", timeout=3) as response:
                    self.assertEqual(response.headers.get_content_type(), "text/css")
                    self.assertIn(b".demo-notice", response.read())
            finally:
                process.terminate()
                process.wait(timeout=5)
                reader.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
