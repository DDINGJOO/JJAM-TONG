import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import threading
from urllib.request import urlopen

from jjamtong.tools.method_evidence.evidence import digest, source_digest
from .runtime import SourceRuntimeWorkspace
from .workspace import SourceWorkspace


class Store:
    def __init__(self): self.requested = []
    def query_traces_for_symbol(self, tenant, source, ref, symbol, limit, offset):
        self.requested.append((tenant, source, ref, symbol, limit, offset))
        return {"traces": [{"traceId": "a" * 32, "spanRecords": 1}], "hasMore": False, "offset": offset, "limit": limit, "reasons": [], "source": {"sourceId": source, "freshness": "CURRENT", "reasons": []}}
    def trace_matches_symbol(self, *_args): return True
    def query_traces_for_route(self, tenant, source, ref, method, route, limit, offset):
        self.requested.append((tenant, source, ref, method, route, limit, offset))
        return {"traces": [], "hasMore": False, "offset": offset, "limit": limit,
                "source": {"freshness": "CURRENT", "reasons": []}, "reasons": []}
    def trace_matches_route(self, *_args): return False
    def query_trace(self, *_args): return {"status": "OBSERVED", "spans": [], "source": {"sourceId": "source", "freshness": "CURRENT", "reasons": []}}


class RuntimeWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); base = Path(self.tmp.name)
        self.root = base / "project"; source = self.root / "board-api/src/main/java/sample"
        source.mkdir(parents=True); self.java = source / "Board.java"; self.java.write_text("package sample; class Board {}\n")
        subprocess.run(("git", "init", "-q", str(self.root)), check=True)
        for key, value in (("user.email", "test@example.invalid"), ("user.name", "test")):
            subprocess.run(("git", "-C", str(self.root), "config", key, value), check=True)
        subprocess.run(("git", "-C", str(self.root), "remote", "add", "origin", "https://example.invalid/repo.git"), check=True)
        subprocess.run(("git", "-C", str(self.root), "add", "."), check=True); subprocess.run(("git", "-C", str(self.root), "commit", "-qm", "fixture"), check=True)
        self.revision = subprocess.check_output(("git", "-C", str(self.root), "rev-parse", "HEAD"), text=True).strip()
        self.artifact = base / "board.jar"; self.artifact.write_bytes(b"artifact"); artifact_sha = hashlib.sha256(b"artifact").hexdigest()
        manifest = {"repository": "https://example.invalid/repo", "revision": self.revision, "build": "b1", "module": "board-api", "artifactSha256": artifact_sha, "sourceState": "clean", "sourceFiles": [{"path": "sample/Board.java", "sha256": hashlib.sha256(self.java.read_bytes()).hexdigest()}]}
        self.manifest = base / "manifest.json"; self.manifest.write_text(json.dumps(manifest))
        symbol = {"module": "board-api", "class": "sample.Board", "name": "create", "descriptor": "()V"}
        index = {"schema": "jjamtong.method-index.v1", "analysisRunId": "run", "buildIdentity": {key: manifest[key] for key in ("repository", "revision", "build", "module", "artifactSha256")}, "config": {"scope": {}, "schema": "x", "adapter": "x", "tools": {}}, "methods": [symbol], "input": {"sourceTreeSha256": source_digest(self.root / "board-api/src/main/java"), "artifactSha256": artifact_sha}, "staticEvidence": {}, "limitations": [], "identityAssurance": "test"}
        index["configSha256"] = digest(index["config"]); index["indexSha256"] = digest(index)
        self.index = base / "index.json"; self.index.write_text(json.dumps(index))
        source_data = {"schema": "jjamtong.service-source.v1", "service": {"name": "test", "revision": self.revision, "dirty": False, "sourceSha256": SourceRuntimeWorkspace._project_frame(self.root)[0], "capturedAt": "now", "scope": "SOURCE_DECLARATIONS", "runtime": "not-collected", "artifact": "not-linked"}, "metrics": {"sourceFiles": 1, "parsedFiles": 1, "failedFiles": 0, "methodCount": 1, "routeCount": 1, "edgeCount": 0, "unresolvedCallCount": 0, "abstractDeclarations": 0, "analysisSeconds": 0, "maxRssBytes": 0}, "modules": [{"id": "board-api", "name": "board-api", "sourceFiles": 1, "methods": 1, "routes": 1}], "limitations": [], "methods": [{"id": "handler", "module": "board-api", "className": "sample.Board", "name": "create", "signature": "()", "path": "board-api/src/main/java/sample/Board.java", "line": 1, "kind": "method", "visibility": "public", "abstract": False, "static": False, "noiseReasons": []}], "endpoints": [{"id": "route", "module": "board-api", "httpMethod": "POST", "path": "/posts", "controller": "sample.Board", "handlerId": "handler", "resolution": "literal", "source": {"path": "board-api/src/main/java/sample/Board.java", "line": 1}, "notes": []}], "edges": [], "calls": [], "diagnostics": {}, "provenance": {"repositoryFingerprintSha256": hashlib.sha256(b"https://example.invalid/repo.git").hexdigest()}}
        snapshot = base / "snapshot.json"; snapshot.write_text(json.dumps(source_data))
        config = {"schema": "jjamtong.service-runtime-binding.v1", "bindings": [{"version": "current", "sourceRoot": str(self.root), "repository": "https://example.invalid/repo", "revision": self.revision, "module": "board-api", "index": str(self.index), "manifest": str(self.manifest), "artifact": str(self.artifact), "tenant": "tenant", "sourceId": "source", "ref": {"runId": "run", "indexSha256": index["indexSha256"]}}]}
        self.config = base / "runtime.json"; self.config.write_text(json.dumps(config)); self.store = Store()
        self.workspace = SourceRuntimeWorkspace(SourceWorkspace(snapshot), self.config, self.store)

    def tearDown(self): self.tmp.cleanup()

    def test_real_source_workspace_links_and_preserves_selection(self):
        result = self.workspace.runtime({"method_id": "handler", "version": "current"})
        self.assertEqual("LINKED", result["availability"]); self.assertEqual({"methodId": "handler"}, result["selection"])
        self.assertEqual("()V", result["symbolSelection"]["descriptor"]); self.assertEqual("CURRENT", result["source"]["freshness"])
        self.assertEqual("NOT_CONFIGURED", self.workspace.runtime_context({})["bindings"][1]["availability"])

    def test_http_dispatches_classes_context_and_trace_detail(self):
        try:
            from jjamtong.tools.evidence_web.server import WorkspaceServer
            from .__main__ import SERVICE_ROUTES
        except ModuleNotFoundError as error:
            if error.name != "psycopg":
                raise
            self.skipTest("optional PostgreSQL driver unavailable")
        with WorkspaceServer(self.workspace, 0, assets={}, routes=SERVICE_ROUTES) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                def get(path):
                    with urlopen("http://127.0.0.1:%s/api/service/%s" % (server.server_port, path), timeout=5) as response:
                        return json.load(response)
                self.assertEqual("LINKED", get("runtime-context")["bindings"][0]["availability"])
                self.assertEqual(1, get("classes?version=current")["total"])
                self.assertEqual("OBSERVED", get("runtime-trace?version=current&method_id=handler&trace_id=" + "b" * 32)["trace"]["status"])
            finally:
                server.shutdown(); thread.join(timeout=5)

    def test_same_revision_dirty_source_is_rejected(self):
        self.java.write_text("package sample; class Board { int changed; }\n")
        self.assertEqual("MISMATCH", self.workspace.runtime({"method_id": "handler"})["availability"]); self.assertEqual([], self.store.requested)

    def test_explicit_layout_binds_logical_module_to_exact_roots(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["sourceRoots"] = ["board-api/src/main/java"]
        self.manifest.write_text(json.dumps(manifest))
        snapshot = self.workspace.source_workspace.current.data
        snapshot["provenance"]["sourceLayout"] = {"schema": "jjamtong.source-layout.v1", "modules": [
            {"id": "board-api", "sourceRoots": ["board-api/src/main/java"]}]}
        config = json.loads(self.config.read_text())
        config["bindings"][0]["sourceRoots"] = ["board-api/src/main/java"]
        self.config.write_text(json.dumps(config))
        workspace = SourceRuntimeWorkspace(self.workspace.source_workspace, self.config, self.store)
        self.assertEqual("LINKED", workspace.runtime({"method_id": "handler"})["availability"])
        config["bindings"][0]["sourceRoots"] = ["other/src/main/java"]
        self.config.write_text(json.dumps(config))
        self.assertEqual("MISMATCH", SourceRuntimeWorkspace(self.workspace.source_workspace, self.config, self.store).runtime({"method_id": "handler"})["availability"])

    def test_trace_membership_is_not_limited_to_list_page(self):
        self.assertEqual("OBSERVED", self.workspace.runtime_trace({"method_id": "handler", "trace_id": "b" * 32})["trace"]["status"])

    def test_bounded_trace_has_trusted_scope_but_legacy_trace_stays_unlimited_and_v1_shaped(self):
        calls = []
        original = self.store.query_trace
        def recorded(*args, **kwargs):
            calls.append(kwargs.get("max_spans", "unbounded"))
            # This legacy fake exposes no keyword cap, unlike the production
            # store; recording preserves the observable bounded contract.
            return original(*args)
        self.store.query_trace = recorded
        bounded = self.workspace.runtime_trace_bounded({"method_id": "handler", "trace_id": "b" * 32})
        legacy = self.workspace.runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual({"tenant": "tenant", "sourceId": "source"}, bounded["runtimeScope"])
        self.assertNotIn("runtimeScope", legacy)
        self.assertEqual([100, "unbounded"], calls)

    def test_cross_module_method_is_unresolved(self):
        self.workspace.source_workspace.current.index["handler"]["module"] = "other"
        result = self.workspace.runtime({"method_id": "handler"})
        self.assertEqual("UNRESOLVED", result["availability"]); self.assertEqual(["SOURCE_METHOD_NOT_IN_EXACT_INDEX"], result["reasons"])

    def test_overload_is_not_selected(self):
        index = json.loads(self.index.read_text()); index["methods"].append({"module": "board-api", "class": "sample.Board", "name": "create", "descriptor": "(I)V"}); index["indexSha256"] = digest({key: value for key, value in index.items() if key != "indexSha256"}); self.index.write_text(json.dumps(index))
        config = json.loads(self.config.read_text()); config["bindings"][0]["ref"]["indexSha256"] = index["indexSha256"]; self.config.write_text(json.dumps(config))
        result = SourceRuntimeWorkspace(self.workspace.source_workspace, self.config, self.store).runtime({"method_id": "handler"})
        self.assertEqual("UNRESOLVED", result["availability"]); self.assertEqual(["OVERLOAD_AMBIGUITY"], result["reasons"])

    def test_invalid_limits_reject_even_when_unconfigured(self):
        workspace = SourceRuntimeWorkspace(self.workspace.source_workspace, None, self.store)
        with self.assertRaisesRegex(ValueError, "Invalid bounded integer"):
            workspace.runtime({"method_id": "handler", "limit": "0"})

    def test_direct_route_query_does_not_promote_handler_candidates(self):
        result = self.workspace.runtime({"endpoint_id": "route", "match": "route"})
        self.assertEqual("HTTP_ROUTE_OBSERVED", result["basis"])
        self.assertEqual([], result["traces"])
        self.assertEqual(("POST", "/posts"), self.store.requested[-1][3:5])
        detail = self.workspace.runtime_trace({"endpoint_id": "route", "match": "route", "trace_id": "a" * 32})
        self.assertEqual("UNRESOLVED", detail["availability"])
        self.assertNotIn("trace", detail)
        with self.assertRaises(ValueError):
            self.workspace.runtime({"method_id": "handler", "match": "route"})


if __name__ == "__main__": unittest.main()
