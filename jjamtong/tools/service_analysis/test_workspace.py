"""Consumer scenarios for API-first exploration, privacy filters and graph bounds."""
import http.client
from hashlib import sha256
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

from jjamtong.tools.evidence_web.server import Handler, QUERY_CONTRACT_HEADER, WorkspaceServer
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


def collected_fixture():
    data = fixture()
    data["calls"] = [
        {"id": "handler:1", "source": "handler", "line": 7, "expression": "validate(…)",
         "resolution": "SOURCE_DECLARATION", "resolutionReason": "SOURCE_DECLARATION", "conditions": []},
        {"id": "private:1", "source": "private", "line": 8, "expression": "client(…)",
         "resolution": "UNRESOLVED", "resolutionReason": "UNRESOLVED_SYMBOL", "conditions": []},
        {"id": "island:1", "source": "island", "line": 9, "expression": "library(…)",
         "resolution": "EXTERNAL_DECLARATION", "resolutionReason": "EXTERNAL_DECLARATION", "conditions": []},
    ]
    data["metrics"]["resolutionReasonCounts"] = {
        "SOURCE_DECLARATION": 1, "UNRESOLVED_SYMBOL": 1, "EXTERNAL_DECLARATION": 1,
    }
    return data


def comparable_fixture():
    data = collected_fixture()
    data["fields"] = []
    data["provenance"] = {
        "repositoryFingerprintSha256": "r" * 64,
        "collectionPolicyFingerprintSha256": "p" * 64,
        "classpathContentFingerprintSha256": "c" * 64,
        "comparisonProvenanceFingerprintSha256": "v" * 64,
    }
    for method in data["methods"]:
        method["fingerprintSha256"] = (method["id"] * 64)[:64]
    for route in data["endpoints"]:
        route["fingerprintSha256"] = (route["id"] * 64)[:64]
    return data


class SourceWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "snapshot.json"
        self.path.write_text(json.dumps(fixture()))
        self.workspace = SourceWorkspace(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_unknown_count_includes_routes_only_present_in_baseline(self):
        baseline_path = Path(self.tmp.name) / "baseline.json"
        for mode in ("parse-failure", "incompatible"):
            with self.subTest(mode=mode):
                baseline, current = comparable_fixture(), comparable_fixture()
                current["endpoints"] = current["endpoints"][:1]
                if mode == "parse-failure":
                    current["metrics"]["failedFiles"] = 1
                else:
                    current["provenance"]["repositoryFingerprintSha256"] = "different"
                baseline_path.write_text(json.dumps(baseline))
                self.path.write_text(json.dumps(current))
                workspace = SourceWorkspace(self.path, baseline_path)
                items = workspace.endpoints({})["items"]
                self.assertEqual(len(items), 2)
                self.assertTrue(all(item["changeStatus"] == "UNKNOWN" for item in items))
                self.assertEqual(workspace.comparison({})["counts"]["unknown"], 2)

    def test_api_entry_points_include_singleton_and_server_search(self):
        result = self.workspace.endpoints({"q": "/HEALTH"})
        self.assertEqual([r["handlerId"] for r in result["items"]], ["single"])
        graph = self.workspace.graph({"method_id": "single"})
        self.assertEqual(graph["edges"], [])
        self.assertEqual([m["id"] for m in graph["methods"]], ["single"])

    def test_classes_preserve_inventory_while_method_filters_are_reversible(self):
        self.assertEqual(self.workspace.summary({})["metrics"]["methodBearingClassCount"], 1)
        self.assertNotIn("methodBearingClassCount", self.workspace.current.data["metrics"])
        result = self.workspace.classes({"q": "BOARD"})
        self.assertEqual(result["coverage"], "METHOD_BEARING_CLASSES")
        self.assertEqual(result["items"], [{"module": "web", "className": "sample.Board",
                                          "methodCount": 6, "privateMethodCount": 1, "endpointCount": 2}])
        self.assertEqual(self.workspace.classes({})["total"], 1)
        visible = self.workspace.methods({"class_name": "sample.Board", "include_private": "false"})
        self.assertEqual(visible["hiddenCount"], 3)
        restored = self.workspace.methods({"class_name": "sample.Board", "focus": "all"})
        self.assertEqual(restored["total"], 6)
        self.assertEqual(self.workspace.methods({"class_name": "sample.Missing", "focus": "all"})["items"], [])

    def test_classes_keep_modules_and_snapshot_versions_separate(self):
        baseline = fixture()
        baseline["methods"][0]["className"] = "sample.OldBoard"
        baseline_path = Path(self.tmp.name) / "class-baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        current = fixture()
        new = dict(current["methods"][0], id="other-handler", module="other")
        current["methods"].append(new)
        current["modules"].append({"id": "other"})
        self.path.write_text(json.dumps(current))
        workspace = SourceWorkspace(self.path, baseline_path)
        first = workspace.classes({"limit": "1"})
        self.assertEqual((first["total"], first["hasMore"], first["items"][0]["module"]), (2, True, "other"))
        second = workspace.classes({"limit": "1", "offset": "1"})
        self.assertEqual((second["hasMore"], second["items"][0]["module"]), (False, "web"))
        old = workspace.classes({"version": "baseline", "q": "OldBoard"})
        self.assertEqual((old["snapshotVersion"], old["items"][0]["className"]), ("baseline", "sample.OldBoard"))
        self.assertEqual(len(workspace.methods({"module": "other", "class_name": "sample.Board", "focus": "all"})["items"]), 1)
        for params in ({"module": "missing"}, {"limit": "201"}, {"offset": "-1"}, {"version": "latest"}, {"include_private": "false"}):
            with self.assertRaises(ValueError):
                workspace.classes(params)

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

    def test_historical_reason_fields_are_explicitly_not_collected(self):
        summary = self.workspace.summary({})["resolutionReasonSummary"]
        self.assertEqual(summary["availability"], "NOT_COLLECTED")
        self.assertEqual(summary["scope"], "WHOLE_ANALYSIS_CALLSITES")
        self.assertNotIn("counts", summary)
        self.assertEqual(self.workspace.method({"id": "handler"})["resolutionReasonSummary"]["availability"],
                         "NOT_COLLECTED")

    def test_collected_reason_counts_keep_total_graph_and_detail_scopes_distinct(self):
        self.path.write_text(json.dumps(collected_fixture()))
        workspace = SourceWorkspace(self.path)
        whole = workspace.summary({})["resolutionReasonSummary"]
        self.assertEqual(whole["availability"], "COLLECTED")
        self.assertEqual(whole["callsiteCount"], 3)
        self.assertEqual(whole["counts"]["EXTERNAL_DECLARATION"], 1)
        detail = workspace.method({"id": "handler"})["resolutionReasonSummary"]
        self.assertEqual(detail["scope"], "SELECTED_METHOD_CALLSITES")
        self.assertEqual(detail["callsiteCount"], 1)
        graph = workspace.graph({"method_id": "handler"})["resolutionReasonSummary"]
        self.assertEqual(graph["scope"], "SELECTED_GRAPH_CALLSITES")
        self.assertEqual(graph["callsiteCount"], 2)
        self.assertNotIn("EXTERNAL_DECLARATION", graph["counts"])
        # Presentation filtering never changes the stored whole-analysis inventory.
        workspace.methods({"include_private": "false"})
        self.assertEqual(workspace.summary({})["resolutionReasonSummary"], whole)

    def test_collected_zero_is_not_historical_absence(self):
        data = fixture()
        data["calls"] = []
        data["metrics"]["resolutionReasonCounts"] = {}
        self.path.write_text(json.dumps(data))
        summary = SourceWorkspace(self.path).summary({})["resolutionReasonSummary"]
        self.assertEqual(summary["availability"], "COLLECTED")
        self.assertEqual(summary["callsiteCount"], 0)
        self.assertEqual(summary["counts"], {})

    def test_malformed_or_unknown_reason_data_is_not_reported_clean(self):
        for counts in ({"UNKNOWN_REASON": 1}, {"SOURCE_DECLARATION": -1},
                       {"SOURCE_DECLARATION": True}, {"SOURCE_DECLARATION": 2},
                       {"SOURCE_DECLARATION": 2, "UNRESOLVED_SYMBOL": 1}):
            data = collected_fixture()
            data["metrics"]["resolutionReasonCounts"] = counts
            self.path.write_text(json.dumps(data))
            summary = SourceWorkspace(self.path).summary({})["resolutionReasonSummary"]
            self.assertEqual(summary["availability"], "INVALID")
            self.assertNotIn("counts", summary)
        data = collected_fixture()
        data["calls"][0]["resolutionReason"] = "UNKNOWN_REASON"
        self.path.write_text(json.dumps(data))
        self.assertEqual(SourceWorkspace(self.path).graph({"method_id": "handler"})
                         ["resolutionReasonSummary"]["availability"], "INVALID")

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
                                     scheme="http", accounts=None, history_hook=None, query_for=None,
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
        command = [sys.executable, "-m", "jjamtong.tools.service_analysis",
                   "--snapshot", str(self.path), "--port", "0"]
        with subprocess.Popen(command, cwd=Path(__file__).resolve().parents[3],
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

    def test_comparison_tracks_shared_callee_cycle_removed_edge_and_unrelated_helper(self):
        baseline = comparable_fixture()
        current = comparable_fixture()
        # A second route reaches the same callee; changing it must affect both routes.
        current["methods"].append(fixture()["methods"][0] | {"id": "second", "name": "second"})
        current["methods"][-1]["fingerprintSha256"] = "s" * 64
        current["endpoints"].append(fixture()["endpoints"][0] | {"id": "second-route", "path": "/second", "handlerId": "second", "fingerprintSha256": "t" * 64})
        current["edges"].append({"source": "second", "target": "private", "kind": "source-resolved", "sites": []})
        next(m for m in current["methods"] if m["id"] == "private")["fingerprintSha256"] = "changed" * 9 + "x"
        # Removing repo -> private is also a comparison seed and cycles terminate.
        current["edges"] = [edge for edge in current["edges"] if not (edge["source"] == "repo" and edge["target"] == "private")]
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        workspace = SourceWorkspace(self.path, baseline_path)
        result = workspace.endpoints({"impact": "changed"})
        statuses = {item["path"]: item["changeStatus"] for item in result["items"]}
        self.assertEqual(statuses["/posts"], "IMPACTED")
        self.assertEqual(statuses["/second"], "ADDED")
        self.assertEqual(workspace.comparison({})["availability"], "AVAILABLE")
        self.assertTrue(next(item for item in result["items"] if item["path"] == "/posts")["impactEvidence"])

    def test_edge_delta_seeds_only_changed_caller_not_shared_unchanged_target(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        # /posts and /health already share private.  Only /health gains a call to it.
        current["edges"].append({"source": "single", "target": "private", "kind": "source-resolved", "sites": []})
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        statuses = {item["path"]: item["changeStatus"]
                    for item in SourceWorkspace(self.path, baseline_path).endpoints({})["items"]}
        self.assertEqual(statuses["/health"], "IMPACTED")
        self.assertEqual(statuses["/posts"], "UNCHANGED")

    def test_reverse_reachability_has_no_silent_depth_cap(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        previous = "handler"
        for index in range(70):
            mid = f"chain-{index}"
            method = fixture()["methods"][0] | {"id": mid, "name": mid, "signature": mid + "()"}
            method["fingerprintSha256"] = (mid * 64)[:64]
            baseline["methods"].append(method)
            current["methods"].append(dict(method))
            baseline["edges"].append({"source": previous, "target": mid, "kind": "source-resolved", "sites": []})
            current["edges"].append({"source": previous, "target": mid, "kind": "source-resolved", "sites": []})
            previous = mid
        next(method for method in current["methods"] if method["id"] == previous)["fingerprintSha256"] = "z" * 64
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        endpoint = next(item for item in SourceWorkspace(self.path, baseline_path).endpoints({})["items"]
                        if item["path"] == "/posts")
        self.assertEqual(endpoint["changeStatus"], "IMPACTED")
        self.assertTrue(endpoint["impactEvidence"][0]["witnessTruncated"])

    def test_comparison_keeps_removed_route_on_baseline_and_requires_provenance_and_hashes(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        current["endpoints"] = [route for route in current["endpoints"] if route["path"] != "/health"]
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        workspace = SourceWorkspace(self.path, baseline_path)
        removed = next(item for item in workspace.endpoints({})["items"] if item["path"] == "/health")
        self.assertEqual((removed["changeStatus"], removed["snapshotVersion"]), ("REMOVED", "baseline"))
        self.assertEqual(workspace.method({"id": removed["handlerId"], "version": "baseline"})["snapshotVersion"], "baseline")
        with self.assertRaises(ValueError):
            SourceWorkspace(self.path).graph({"method_id": "single", "version": "baseline"})
        del current["methods"][0]["fingerprintSha256"]
        self.path.write_text(json.dumps(current))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "PARTIAL")
        current["provenance"]["repositoryFingerprintSha256"] = "other" * 13
        self.path.write_text(json.dumps(current))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "INCOMPATIBLE")

    def test_parse_failure_is_partial_not_unchanged(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        current["metrics"]["failedFiles"] = 1
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        workspace = SourceWorkspace(self.path, baseline_path)
        self.assertEqual(workspace.comparison({})["availability"], "PARTIAL")
        self.assertTrue(all(item["changeStatus"] == "UNKNOWN" for item in workspace.endpoints({})["items"]))

    def test_parse_failure_cannot_prove_route_removed_or_added(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        current["endpoints"] = [route for route in current["endpoints"] if route["path"] != "/health"]
        current["metrics"]["failedFiles"] = 1
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        routes = SourceWorkspace(self.path, baseline_path).endpoints({})["items"]
        health = next(route for route in routes if route["path"] == "/health")
        self.assertEqual(health["changeStatus"], "UNKNOWN")
        self.assertEqual(health["snapshotVersion"], "baseline")

    def test_field_or_constant_delta_is_partial_unknown_not_unchanged(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        baseline["fields"] = [{"key": "field", "fingerprintSha256": "a" * 64}]
        current["fields"] = [{"key": "field", "fingerprintSha256": "b" * 64}]
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        workspace = SourceWorkspace(self.path, baseline_path)
        comparison = workspace.comparison({})
        self.assertEqual(comparison["availability"], "PARTIAL")
        self.assertIn("field or constant", " ".join(comparison["limitations"]).lower())
        self.assertTrue(all(item["changeStatus"] == "UNKNOWN" for item in workspace.endpoints({})["items"]))

    def test_old_snapshot_without_field_fingerprints_is_partial(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        del baseline["fields"]
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        comparison = SourceWorkspace(self.path, baseline_path).comparison({})
        self.assertEqual(comparison["availability"], "PARTIAL")
        self.assertIn("fingerprint", " ".join(comparison["limitations"]).lower())

    def test_classpath_content_and_historical_provenance_cannot_prove_unchanged(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        current["provenance"]["classpathContentFingerprintSha256"] = "d" * 64
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "INCOMPATIBLE")

    def test_line_only_method_and_route_shifts_remain_unchanged(self):
        baseline, current = comparable_fixture(), comparable_fixture()
        for method in current["methods"]:
            method["line"] += 100
        for route in current["endpoints"]:
            route["source"] = dict(route["source"], line=route["source"]["line"] + 100)
        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        self.path.write_text(json.dumps(current))
        statuses = {item["changeStatus"] for item in SourceWorkspace(self.path, baseline_path).endpoints({})["items"]}
        self.assertEqual(statuses, {"UNCHANGED"})
        del current["provenance"]["comparisonProvenanceFingerprintSha256"]
        self.path.write_text(json.dumps(current))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "INCOMPATIBLE")

    def test_v1_capture_content_can_change_while_comparison_policy_stays_fixed(self):
        def snapshot(content, *, budget=20_000, capture_digest=None):
            data = comparable_fixture()
            identity = {key: "v1" for key in (
                "javaVersion", "parser", "typePolicy", "parsePolicy", "guardPolicy", "snapshotPolicy",
                "analyzerImplementationSha256", "launcherImplementationSha256", "launcherParsePolicy",
                "sourceLayoutFingerprintSha256",
            )}
            identity.update({
                "classpathContentFingerprintSha256": data["provenance"]["classpathContentFingerprintSha256"],
                "collectionBudgets": {"maxSelectedSourceFiles": budget},
                "inputCapture": {"mode": "PRIVATE_STAGED_SELECTED_JAVA_V1", "digestAlgorithm": "SHA-256",
                                 "entryCount": 1, "totalBytes": len(content),
                                 "manifestSha256": capture_digest if capture_digest is not None else sha256(content).hexdigest()},
            })
            encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
            data["provenance"].update(identity, comparisonProvenanceFingerprintSha256=sha256(encoded).hexdigest())
            return data

        baseline_path = Path(self.tmp.name) / "baseline.json"
        baseline_path.write_text(json.dumps(snapshot(b"source v1")))
        current = snapshot(b"changed source v2")
        current["endpoints"][0]["path"] = "/posts/v2"
        self.path.write_text(json.dumps(current))
        comparison = SourceWorkspace(self.path, baseline_path).comparison({})
        self.assertEqual(comparison["availability"], "AVAILABLE")
        self.assertEqual((comparison["counts"]["added"], comparison["counts"]["removed"]), (1, 1))

        current["provenance"]["inputCapture"]["totalBytes"] += 1
        self.path.write_text(json.dumps(current))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "INCOMPATIBLE")

        current = snapshot(b"source v1")
        current["provenance"]["inputCapture"]["totalBytes"] += 1
        self.path.write_text(json.dumps(current))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "INCOMPATIBLE")

        self.path.write_text(json.dumps(snapshot(b"changed source v2", budget=100)))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "INCOMPATIBLE")

        self.path.write_text(json.dumps(snapshot(b"changed source v2", capture_digest="z" * 64)))
        self.assertEqual(SourceWorkspace(self.path, baseline_path).comparison({})["availability"], "INCOMPATIBLE")

    def test_duplicate_semantic_routes_are_rejected(self):
        data = fixture()
        data["endpoints"].append(dict(data["endpoints"][0], id="conflicting-route"))
        self.path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Duplicate semantic route"):
            SourceWorkspace(self.path)

    def test_graph_preserves_method_diagnostics(self):
        data = collected_fixture()
        data["diagnostics"] = {"handler": [{"code": "UNRESOLVED_CALL", "count": 2, "message": "Call cannot be resolved."}]}
        self.path.write_text(json.dumps(data))
        graph = SourceWorkspace(self.path).graph({"method_id": "handler"})
        self.assertEqual(graph["status"], "PARTIAL")
        self.assertEqual(graph["diagnostics"][0]["code"], "UNRESOLVED_CALL")


if __name__ == "__main__":
    unittest.main()
