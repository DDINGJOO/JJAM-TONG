r"""Replay the public Trace comparison route with Python's HTTP client.

python3 -B -m unittest discover -s tests -p 'test_trace_integrity_history_http.py' -v
uses a socket pair for the file-backed cases. Set JJAMTONG_TEST_TRACE_HISTORY_HTTP=1
to require real loopback HTTP. With Psycopg 3.2.12 and a freshly initialized
PostgreSQL 17.11 cluster listening only on its private Unix socket, replay with:

    PGHOST=/absolute/private/socket PGPORT=5432 PGUSER=runner PGDATABASE=postgres \
    JJAMTONG_TEST_TRACE_HISTORY=1 JJAMTONG_TEST_TRACE_HISTORY_HTTP=1 \
    python3 -B -m unittest discover -s tests -p 'test_trace_integrity_history*.py' -v

The synthetic cluster's runner must be able to create databases, schemas and
unprivileged LOGIN roles. The live capture case uses two temporary app processes,
a scratch Git fixture for the exact source binding, and a separate runtime DB.
It ingests the original, compares the captures, and queries history over HTTP.
Leave PGHOSTADDR and PGSERVICE unset.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from secrets import token_hex
from selectors import DefaultSelector, EVENT_READ
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.tools.evidence_web.server import Handler, WorkspaceServer
from jjamtong.tools.method_evidence.evidence import RESOURCE_KEYS, digest
from jjamtong.tools.module_sources import module_digest, project_frame, records
from jjamtong.tools.service_analysis.__main__ import QUERY_CONTRACT, SERVICE_ROUTES
from jjamtong.tools.service_analysis.runtime import SourceRuntimeWorkspace
from jjamtong.tools.service_analysis.trace_integrity import TraceIntegrityWorkspace
from jjamtong.tools.service_analysis.workspace import SourceWorkspace
from jjamtong.tools.trace_integrity.compare import compare

from tests import test_trace_integrity_history as fixtures


TRACE_ID = fixtures.TRACE_ID
PRIVATE_ATTRIBUTE = "synthetic-private-attribute"
LOOPBACK = os.environ.get("JJAMTONG_TEST_TRACE_HISTORY_HTTP") == "1"


def _get(client, route="trace-integrity", **options):
    params = {"trace_id": TRACE_ID, **options}
    if "endpoint_id" not in params:
        params.setdefault("method_id", "inventory-check")
    client.request("GET", f"/api/service/{route}?{urlencode(params)}",
                   headers={"X-JJAM-TONG-Query-Contract": QUERY_CONTRACT})
    with client.getresponse() as response:
        assert response.getheader("X-JJAM-TONG-Query-Contract") == QUERY_CONTRACT
        return response.status, json.load(response)


@contextmanager
def _consumer(workspace, *, loopback):
    if loopback:
        with WorkspaceServer(workspace, 0, assets={}, routes=SERVICE_ROUTES, query_contract=QUERY_CONTRACT) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                def get(**options):
                    client = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                    try:
                        return _get(client, **options)
                    finally:
                        client.close()

                yield get
            finally:
                server.shutdown()
                thread.join(timeout=5)
        return

    server = SimpleNamespace(scheme="http", authorities={"127.0.0.1"}, accounts=None, assets={},
                             routes=SERVICE_ROUTES, workspace=workspace, query_contract=QUERY_CONTRACT,
                             query_for=None, inline_styles=(), history_hook=None)

    def get(**options):
        receiver, sender = socket.socketpair()
        with receiver, sender:
            sender.settimeout(5)
            thread = Thread(target=Handler, args=(receiver, ("127.0.0.1", 0), server), daemon=True)
            client = HTTPConnection("127.0.0.1", timeout=5)
            client.sock = sender
            thread.start()
            try:
                return _get(client, **options)
            finally:
                client.close()
                thread.join(timeout=5)

    yield get


class _SelectedRuntime(fixtures._Runtime):
    def runtime_trace_bounded(self, params, *, max_spans):
        if params["trace_id"] != TRACE_ID or params.get("method_id") != "inventory-check":
            return {"availability": "UNRESOLVED"}
        return super().runtime_trace_bounded(params, max_spans=max_spans)

    def runtime_trace(self, params):
        return self.runtime_trace_bounded(params, max_spans=1)


def _capture(path, batches):
    with path.open("w", encoding="utf-8") as output:
        for batch in batches:
            resource = {"resource": {}, "scopeSpans": [{"scope": {"name": "checkout"}, "spans": [
                {"traceId": trace_id, "spanId": f"{span:016x}", "name": name,
                 "attributes": [{"key": PRIVATE_ATTRIBUTE, "value": {"stringValue": "local-test-only"}}]}
                for trace_id, span, name in batch]}]}
            output.write(json.dumps(resource) + "\n")


def _comparison_entries(root, scope):
    original, candidate, empty = (root / name for name in ("retained.jsonl", "replay.jsonl", "empty.jsonl"))
    other_trace = "c" * 32
    _capture(original, [[(TRACE_ID, 1, "removed"), (TRACE_ID, 2, "old"), (other_trace, 4, "unrelated")]])
    _capture(candidate, [[(other_trace, 4, "updated")], [(TRACE_ID, 2, "new")], [(TRACE_ID, 3, "added")]])
    empty.touch()
    window = {"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T05:00:00Z"}
    first = {**scope, "generation": "first-export", "authority": "synthetic-exporter", "window": window}
    second = {**first, "generation": "fresh-export"}
    entries = []
    for identifier, path, limits in (("a-changed", candidate, {}), ("b-missing", root / "absent.jsonl", {}),
                                     ("c-empty", empty, {}), ("d-budget", candidate, {"max_spans": 2})):
        report = compare(original, path, first, second, trace_id=TRACE_ID, **limits)
        entries.append(fixtures._entry(identifier, report))
    entries.append(fixtures._entry("e-window", fixtures._unknown_window(root, scope)))
    return entries, {"original": hashlib.sha256(original.read_bytes()).hexdigest(),
                     "candidate": hashlib.sha256(candidate.read_bytes()).hexdigest()}


def _future_report(version="trace-integrity-v3"):
    return {"version": version, "selection": {"traceId": TRACE_ID},
            "provenance": {"sourceId": "private-future-source"},
            "result": "MATCHED_INPUTS", "path": "/private/future-capture"}


_QUOTE_APP = '''\
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
from time import time_ns

capture, mode, attributes = sys.argv[1:]
resource = {"attributes": json.loads(attributes)}


def attribute(key, value):
    return {"key": key, "value": {"stringValue": value}}


class Quotes(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path != "/shipping/quote":
            self.send_error(404)
            return
        trace_id = self.headers["X-Test-Trace-Id"]

        def start_span(name, kind, attrs, parent=None):
            # Stable IDs deliberately let the test compare the same key across runs.
            span_id = sha256(f"{trace_id}:{name}".encode()).hexdigest()[:16]
            span = {"traceId": trace_id, "spanId": span_id, "name": name, "kind": kind,
                    "startTimeUnixNano": str(time_ns()), "attributes": attrs}
            if parent:
                span["parentSpanId"] = parent
            return span

        route = start_span("shipping.quote", 2, [attribute("http.request.method", self.command),
                                                 attribute("http.route", self.path)])
        operation = "flat-rate" if mode == "original" else "weight-rate"
        work = start_span(operation, 1, [attribute("synthetic-private-attribute", "fixture-only-price")],
                          route["spanId"])
        price = 7 if operation == "flat-rate" else 2 * 5
        work["endTimeUnixNano"] = str(time_ns())
        body = json.dumps({"price": price}).encode()
        route["attributes"].append(attribute("app.quote.price", str(price)))
        route["endTimeUnixNano"] = str(time_ns())
        batches = [[route, work]] if mode == "original" else [[route], [work]]
        with Path(capture).open("a", encoding="utf-8") as output:
            for spans in batches:
                output.write(json.dumps({"resource": resource, "scopeSpans": [{"spans": spans}]}) + "\\n")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


with HTTPServer(("127.0.0.1", 0), Quotes) as server:
    print(server.server_port, flush=True)
    server.serve_forever()
'''


def _capture_quote(artifact, capture, mode, trace_id, resource):
    attrs = [{"key": RESOURCE_KEYS[key], "value": {"stringValue": value}}
             for key, value in resource.items()]
    with subprocess.Popen([sys.executable, "-I", "-B", str(artifact), str(capture), mode, json.dumps(attrs)],
                          cwd=artifact.parent, stdout=subprocess.PIPE, text=True) as app:
        try:
            with DefaultSelector() as ready:
                ready.register(app.stdout, EVENT_READ)
                if not ready.select(timeout=5):
                    raise RuntimeError("The quote app did not publish a loopback port")
                port = app.stdout.readline().strip()
            if not port.isdecimal():
                raise RuntimeError("The quote app exited before publishing a loopback port")
            client = HTTPConnection("127.0.0.1", int(port), timeout=5)
            try:
                client.request("GET", "/shipping/quote", headers={"X-Test-Trace-Id": trace_id})
                with client.getresponse() as response:
                    return response.status, json.load(response)
            finally:
                client.close()
        finally:
            app.terminate()
            try:
                app.wait(timeout=5)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait(timeout=5)


def _quote_binding(root, tenant, source_id):
    # Route selection verifies these synthetic source declarations. The observed
    # SERVER span is produced by the running Python artifact, independently.
    project = root / "synthetic-dispatch"
    source_roots = ["components/gateway/source"]
    source = project / source_roots[0] / "dispatch/Quotes.java"
    source.parent.mkdir(parents=True)
    source.write_text("package dispatch; class Quotes { int quote() { return 0; } }\n", encoding="utf-8")
    repository = "local:synthetic-dispatch"
    git_env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull}

    def git(*args):
        return subprocess.run(("git", "-C", str(project), "-c", "core.hooksPath=/dev/null", *args),
                              env=git_env, check=True, capture_output=True, text=True, timeout=5).stdout.strip()

    git("init", "--quiet", "--template=")
    git("config", "remote.origin.url", repository)
    git("add", "--", str(source.relative_to(project)))
    git("-c", "user.name=Trace history test", "-c", "user.email=trace-history@example.invalid",
        "commit", "--quiet", "--no-gpg-sign", "-m", "Synthetic route declaration")
    revision = git("rev-parse", "HEAD")

    artifact = root / "quote_app.py"
    artifact.write_text(_QUOTE_APP, encoding="utf-8")
    artifact_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
    module = "dispatch-gateway"
    identity = {"repository": repository, "revision": revision, "module": module,
                "build": "quote-runtime", "artifactSha256": artifact_hash}
    symbol = {"module": module, "class": "dispatch.Quotes", "name": "quote", "descriptor": "()I"}
    config = {"schema": "jjamtong.methods.v1", "adapter": "synthetic-test", "tools": {}}
    index = {"schema": "jjamtong.method-index.v1", "analysisRunId": "shipping-quote-run",
             "buildIdentity": identity, "config": config, "configSha256": digest(config), "methods": [symbol],
             "input": {"artifactSha256": artifact_hash, "sourceTreeSha256": module_digest(project, source_roots)},
             "provenance": {"adapterVersion": "synthetic-test"}, "identityAssurance": "synthetic route fixture",
             "staticEvidence": {name: {"version": "synthetic-test", "methods": [symbol], "calls": []}
                                for name in ("javaparser", "wala")},
             "limitations": ["Synthetic route declarations for runtime selection."]}
    index["indexSha256"] = digest(index)
    scope = {"tenant": tenant, "sourceId": source_id,
             "snapshot": {"runId": index["analysisRunId"], "indexSha256": index["indexSha256"]}}

    def publish(name, value):
        path = root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    manifest_path = publish("manifest.json", {**identity, "sourceState": "clean", "sourceRoots": source_roots,
                                             "sourceFiles": records(project, source_roots)})
    index_path = publish("index.json", index)
    runtime_path = publish("runtime.json", {"schema": "jjamtong.service-runtime-binding.v1", "bindings": [
        {"version": "current", "sourceRoot": str(project), "sourceRoots": source_roots, "repository": repository,
         "revision": revision, "module": module, "index": str(index_path), "manifest": str(manifest_path),
         "artifact": str(artifact), "tenant": tenant, "sourceId": source_id, "ref": scope["snapshot"]}]})
    snapshot_path = publish("snapshot.json", {"schema": "jjamtong.service-source.v1",
        "service": {"name": "shipping-quotes", "revision": revision, "dirty": False,
                    "sourceSha256": project_frame(project, source_roots)},
        "methods": [{"id": "quote-handler", "kind": "method", "module": module, "className": symbol["class"], "name": symbol["name"],
                     "signature": "()", "path": str(source.relative_to(project))}], "edges": [],
        "endpoints": [{"id": "quote-endpoint", "module": module, "httpMethod": "GET", "path": "/shipping/quote",
                       "controller": symbol["class"], "handlerId": "quote-handler", "resolution": "literal"}],
        "provenance": {"repositoryFingerprintSha256": hashlib.sha256(repository.encode()).hexdigest(),
                       "sourceLayout": {"schema": "jjamtong.source-layout.v1", "modules": [
                           {"id": module, "sourceRoots": source_roots}]}}})
    return artifact, index, scope, snapshot_path, runtime_path


class FileTraceHistoryHTTPTests(unittest.TestCase):
    def test_public_response_preserves_changes_and_failure_reasons(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            scope = {"tenant": "orchard.example", "sourceId": "stockroom/inventory",
                     "snapshot": {"runId": "inventory-v4", "indexSha256": "2" * 64}}
            entries, input_hashes = _comparison_entries(root, scope)
            unsupported = fixtures._entry("foreign-format", _future_report())
            registry = fixtures._registry(root, [*entries[:1], unsupported, *entries[1:]],
                                          diagnostic_scopes={"e-window": scope})
            runtime = _SelectedRuntime(scope)
            with _consumer(TraceIntegrityWorkspace(runtime, registry), loopback=LOOPBACK) as get:
                status, response = get()
                self.assertEqual((200, "AVAILABLE", scope), (status, response["status"], response["scope"]))
                self.assertEqual(["UNSUPPORTED_REPORT_VERSION"], response["reasonCodes"])
                regular = {report["id"]: report for report in response["reports"]}
                self.assertEqual({entry[0] for entry in entries[:-1]}, regular.keys())
                changed = regular["a-changed"]
                self.assertEqual("MISMATCH", changed["result"])
                self.assertEqual({"missing": 1, "added": 1, "changed": 1, "duplicateCountChanged": 0}, changed["counts"])
                self.assertEqual(input_hashes, {side: item["contentSha256"] for side, item in changed["inputs"].items()})
                self.assertEqual("synthetic-exporter", changed["provenance"]["candidate"]["authority"])
                self.assertEqual(("UNVERIFIED", False, "NOT_INDEPENDENTLY_AUTHENTICATED"),
                                 (response["policy"]["historicalIntegrity"], response["policy"]["automaticAdoption"],
                                  response["policy"]["sourceAuthentication"]))
                for identifier, reason, outcome in (("b-missing", "UNAVAILABLE_INPUT", "UNAVAILABLE_INPUTS"),
                                                     ("c-empty", "EMPTY_INPUT", "PARTIAL_INPUTS"),
                                                     ("d-budget", "SPAN_LIMIT", "PARTIAL_INPUTS")):
                    self.assertEqual(outcome, regular[identifier]["result"])
                    self.assertIn(reason, regular[identifier]["reasons"])
                diagnostic, = response["comparisonDiagnostics"]
                self.assertEqual(("INVALID_COMPARISON", ["INVALID_DESCRIPTOR_VALUE"], "UNVERIFIED"),
                                 (diagnostic["result"], diagnostic["reasons"], diagnostic["provenanceStatus"]))
                self.assertEqual(entries[-1][2], diagnostic["sha256"])
                self.assertNotIn("provenance", diagnostic)
                for private in (str(root), PRIVATE_ATTRIBUTE, "local-test-only", "spanId",
                                unsupported[0], unsupported[2], "trace-integrity-v3",
                                "private-future-source", "/private/future-capture"):
                    self.assertNotIn(private, json.dumps(response))
                self.assertEqual("UNVERIFIED", get(route="runtime-trace")[1]["trace"]["historicalIntegrity"])
                for options in ({"path": str(registry)}, {"tenant": "escape"}, {"source_id": "escape"}, {"run_id": "escape"}):
                    self.assertEqual(400, get(**options)[0])
                self.assertEqual("UNRESOLVED", get(trace_id="f" * 32)[1]["status"])
                runtime.scope = {**scope, "snapshot": {**scope["snapshot"], "indexSha256": "3" * 64}}
                foreign = get()[1]
                self.assertEqual(("NOT_FOUND", []), (foreign["status"], foreign["reports"]))
                self.assertNotIn("comparisonDiagnostics", foreign)
                self.assertNotIn("reasonCodes", foreign)
            self.assertEqual(input_hashes["original"], hashlib.sha256((root / "retained.jsonl").read_bytes()).hexdigest())
            self.assertEqual(input_hashes["candidate"], hashlib.sha256((root / "replay.jsonl").read_bytes()).hexdigest())

    def test_unsupported_only_does_not_disclose_an_unscoped_report(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = compare(root / "wrong-original", root / "wrong-candidate", {}, {})
            for report in (legacy, _future_report("trace-integrity-v17")):
                with self.subTest(version=report["version"]):
                    entry = fixtures._entry("report-id", report)
                    registry = fixtures._registry(root, [entry])
                    with _consumer(TraceIntegrityWorkspace(_SelectedRuntime(), registry), loopback=LOOPBACK) as get:
                        status, response = get()
                        self.assertEqual((200, "UNSUPPORTED", []), (status, response["status"], response["reports"]))
                        self.assertEqual(["UNSUPPORTED_REPORT_VERSION"], response["reasonCodes"])
                        self.assertNotIn("comparisonDiagnostics", response)
                        for private in (entry[0], entry[2], report["version"], "/private/future-capture"):
                            self.assertNotIn(private, json.dumps(response))
                        unresolved = get(trace_id="f" * 32)[1]
                        self.assertEqual("UNRESOLVED", unresolved["status"])
                        self.assertNotIn("reasonCodes", unresolved)

    def test_invalid_registry_data_does_not_become_an_unsupported_version_warning(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            valid = fixtures._entry("known-format", fixtures._report())
            future = fixtures._entry("unknown-format", _future_report())
            duplicate_json = b'{"version":"trace-integrity-v2","version":"trace-integrity-v3"}'
            cases = (
                (("wrong-hash", future[1], "0" * 64), None),
                (("duplicate-json", duplicate_json, hashlib.sha256(duplicate_json).hexdigest()), None),
                (fixtures._entry("wrong-version-type", _future_report(3)), None),
                (future, {future[0]: {"tenant": "incomplete-scope"}}),
            )
            for entry, bindings in cases:
                with self.subTest(entry=entry[0]):
                    registry = fixtures._registry(root, [valid, entry], diagnostic_scopes=bindings)
                    with _consumer(TraceIntegrityWorkspace(_SelectedRuntime(), registry), loopback=LOOPBACK) as get:
                        status, response = get()
                        self.assertEqual((200, "UNAVAILABLE", []), (status, response["status"], response["reports"]))
                        self.assertNotIn("reasonCodes", response)
                        self.assertNotIn("comparisonDiagnostics", response)


@unittest.skipUnless(fixtures.OPT_IN, "requires isolated PostgreSQL 17.11 and loopback HTTP")
class PostgresTraceHistoryHTTPTests(fixtures._SyntheticPostgresHistory, unittest.TestCase):
    @unittest.skipUnless(LOOPBACK, "requires JJAMTONG_TEST_TRACE_HISTORY_HTTP=1 for live app capture")
    def test_live_app_captures_link_through_ingest_and_public_history(self):
        from jjamtong.collectors.trace_ingest.ingest import TraceIngest

        # The product store uses fixed schema names, so give it its own new DB.
        database_name = self.schema + "-runtime"
        database = fixtures.sql.Identifier(database_name)
        with fixtures.psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(fixtures.sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(database))

        def drop_runtime_database():
            with fixtures.psycopg.connect(self.dsn, autocommit=True) as conn:
                conn.execute(fixtures.sql.SQL("DROP DATABASE {}").format(database))

        self.addCleanup(drop_runtime_database)
        store = TraceIngest(fixtures.make_conninfo(self.dsn, dbname=database_name))
        store.evidence.initialize()
        store.initialize()

        with TemporaryDirectory() as directory:
            root = Path(directory)
            tenant, source_id = self.scope["tenant"], self.scope["sourceId"]
            artifact, index, scope, snapshot, runtime_config = _quote_binding(root, tenant, source_id)
            self.assertTrue(store.evidence.publish(tenant, index))
            ref = SnapshotRef(tenant, scope["snapshot"]["runId"], scope["snapshot"]["indexSha256"])
            telemetry_config = digest({"export": "loopback-resource-jsonl"})
            resource = {**index["buildIdentity"], "configSha256": telemetry_config}
            trace_id = token_hex(16)
            original, candidate = root / "archive.jsonl", root / "reacquired.jsonl"
            start = datetime.now(timezone.utc)
            self.assertEqual((200, {"price": 7}), _capture_quote(artifact, original, "original", trace_id, resource))
            self.assertEqual((200, {"price": 10}), _capture_quote(artifact, candidate, "candidate", trace_id, resource))
            window = {"from": start.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                      "to": (datetime.now(timezone.utc) + timedelta(microseconds=1))
                      .isoformat(timespec="microseconds").replace("+00:00", "Z")}
            originals = {"original": original.read_bytes(), "candidate": candidate.read_bytes()}
            self.assertEqual((1, 2), tuple(len(raw.splitlines()) for raw in originals.values()))
            hashes = {side: hashlib.sha256(raw).hexdigest() for side, raw in originals.items()}
            left = {**scope, "generation": "batch-export", "authority": "local-test-exporter", "window": window}
            right = {**left, "generation": "split-export"}
            changed = compare(original, candidate, left, right, trace_id=trace_id)
            lost = compare(original, root / "missing.jsonl", left, right, trace_id=trace_id)
            unknown = compare(original, candidate, left, {**right, "window": {**window, "to": None}}, trace_id=trace_id)
            entries = [fixtures._entry(name, report) for name, report in (
                ("capture-changed", changed), ("capture-lost", lost), ("capture-unknown-window", unknown))]
            self.assertEqual(3, self.writer.register(trace_id, scope, entries))

            runtime = SourceRuntimeWorkspace(SourceWorkspace(snapshot), runtime_config, store)
            selection = {"endpoint_id": "quote-endpoint", "match": "route", "trace_id": trace_id}
            workspace = TraceIntegrityWorkspace(runtime, history={(tenant, source_id): self.reader})
            with _consumer(workspace, loopback=True) as get:
                status, absent = get(**selection)
                self.assertEqual((200, "UNRESOLVED", []), (status, absent["status"], absent["reports"]))
                self.assertNotIn("scope", absent)
                before_ingest = get(route="runtime-trace", **selection)[1]
                self.assertEqual(["TRACE_NOT_OBSERVED_FOR_SELECTION"], before_ingest["reasons"])

                ingested = store.ingest(tenant, source_id, original, ref, telemetry_config)
                self.assertEqual(("INGESTED", 2, 0, 0),
                                 (ingested["status"], ingested["accepted"], ingested["rejected"], ingested["conflicts"]))
                trace_status, runtime_result = get(route="runtime-trace", **selection)
                self.assertEqual((200, "LINKED", "HTTP_ROUTE_OBSERVED", "OBSERVED"),
                                 (trace_status, runtime_result["availability"], runtime_result["basis"],
                                  runtime_result["trace"]["status"]))
                stored_spans = runtime_result["trace"]["spans"]
                server_span, = [span for span in stored_spans if span["spanKind"] == "SERVER"]
                child_span, = [span for span in stored_spans if span["parentSpanId"] == server_span["spanId"]]
                self.assertEqual(2, len(stored_spans))
                self.assertEqual(("GET", "/shipping/quote"), (server_span["httpMethod"], server_span["httpRoute"]))
                for kind, span in (("changed", server_span), ("missing", child_span)):
                    self.assertEqual([{"traceId": trace_id, "spanId": span["spanId"]}], changed["differences"][kind])

                status, page = get(**selection)
                self.assertEqual((200, "AVAILABLE", scope), (status, page["status"], page["scope"]))
                conflict, missing = page["reports"]
                self.assertEqual(("capture-changed", "MISMATCH", "trace-integrity-v2"),
                                 (conflict["id"], conflict["result"], conflict["comparisonVersion"]))
                self.assertEqual({"missing": 1, "added": 1, "changed": 1, "duplicateCountChanged": 0}, conflict["counts"])
                self.assertEqual({"original": left, "candidate": right}, conflict["provenance"])
                self.assertEqual(hashes, {side: item["contentSha256"] for side, item in conflict["inputs"].items()})
                self.assertEqual(("capture-lost", "UNAVAILABLE_INPUTS",
                                  ["EMPTY_INPUT", "SELECTED_TRACE_MISSING_CANDIDATE", "UNAVAILABLE_INPUT"]),
                                 (missing["id"], missing["result"], missing["reasons"]))
                diagnostic, = page["comparisonDiagnostics"]
                self.assertEqual(("capture-unknown-window", ["INVALID_DESCRIPTOR_VALUE"], "UNVERIFIED"),
                                 (diagnostic["id"], diagnostic["reasons"], diagnostic["provenanceStatus"]))
                for field in ("limits", "inputs", "provenance", "counts"):
                    self.assertNotIn(field, diagnostic)
                self.assertEqual((False, "UNVERIFIED", "NOT_INDEPENDENTLY_AUTHENTICATED"),
                                 (page["policy"]["automaticAdoption"], page["policy"]["historicalIntegrity"],
                                  page["policy"]["sourceAuthentication"]))
                self.assertEqual(400, get(**selection, path=str(candidate))[0])
                self.assertEqual((200, runtime_result), get(route="runtime-trace", **selection))
                for private in (str(root), PRIVATE_ATTRIBUTE, "fixture-only-price"):
                    self.assertNotIn(private, json.dumps(page))
            self.assertEqual(originals, {"original": original.read_bytes(), "candidate": candidate.read_bytes()})

    def test_mixed_versions_preserve_verified_rows_and_allow_paging_past_unsupported_rows(self):
        with TemporaryDirectory() as directory:
            diagnostic = fixtures._entry("c-window", fixtures._unknown_window(Path(directory), self.scope))
        compared = fixtures._entry("b-compared", fixtures._report())
        future = fixtures._entry("a-new-format", _future_report())
        with self.assertRaises(ValueError):
            self.writer.register(TRACE_ID, self.scope, [compared, future])
        self.assertEqual(2, self.writer.register(TRACE_ID, self.scope, [compared, diagnostic]))

        table = fixtures.sql.Identifier(self.schema, "reports")
        insert = fixtures.sql.SQL("INSERT INTO {} (report_id, trace_id, tenant, source_id, run_id, index_sha256,"
                                  " digest, report_bytes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)").format(table)

        def insert_stored_entry(entry, scope):
            identifier, raw, digest = entry
            snapshot = scope["snapshot"]
            with fixtures.psycopg.connect(fixtures.make_conninfo(self.dsn, user=self.write_role)) as conn:
                conn.execute(insert, (identifier, TRACE_ID, scope["tenant"], scope["sourceId"],
                                      snapshot["runId"], snapshot["indexSha256"], digest, raw))

        # Simulate bytes stored by a newer writer using the existing SQL role.
        insert_stored_entry(future, self.scope)
        foreign_scope = {**self.scope, "snapshot": {**self.scope["snapshot"], "runId": "previous-run"}}
        insert_stored_entry(("foreign-format", future[1], future[2]), foreign_scope)
        runtime = _SelectedRuntime(self.scope)
        workspace = TraceIntegrityWorkspace(runtime, history={(self.scope["tenant"], self.scope["sourceId"]): self.reader})
        with _consumer(workspace, loopback=True) as get:
            status, mixed = get()
            self.assertEqual((200, "AVAILABLE", ["UNSUPPORTED_REPORT_VERSION"]),
                             (status, mixed["status"], mixed["reasonCodes"]))
            self.assertEqual([compared[0]], [row["id"] for row in mixed["reports"]])
            self.assertEqual([(diagnostic[0], ["INVALID_DESCRIPTOR_VALUE"])],
                             [(row["id"], row["reasons"]) for row in mixed["comparisonDiagnostics"]])
            self.assertEqual("UNVERIFIED", mixed["policy"]["historicalIntegrity"])
            status, first = get(limit=1)
            self.assertEqual((200, "UNSUPPORTED", [], ["UNSUPPORTED_REPORT_VERSION"]),
                             (status, first["status"], first["reports"], first["reasonCodes"]))
            cursor = first["nextCursor"]
            self.assertTrue(cursor)
            self.assertNotIn("comparisonDiagnostics", first)
            status, rest = get(limit=2, cursor=cursor)
            self.assertEqual((200, mixed["reports"], mixed["comparisonDiagnostics"], None),
                             (status, rest["reports"], rest["comparisonDiagnostics"], rest["nextCursor"]))
            self.assertNotIn("reasonCodes", rest)
            status, detail = get(report_id=future[0])
            self.assertEqual((200, "UNSUPPORTED", [], None, ["UNSUPPORTED_REPORT_VERSION"]),
                             (status, detail["status"], detail["reports"], detail["nextCursor"], detail["reasonCodes"]))
            self.assertNotIn("comparisonDiagnostics", detail)
            for response in (mixed, first, detail):
                for private in (future[0], future[2], "trace-integrity-v3", "private-future-source",
                                "/private/future-capture", "previous-run"):
                    self.assertNotIn(private, json.dumps(response))
            runtime.scope = foreign_scope
            self.assertEqual("NOT_FOUND", get(report_id=future[0])[1]["status"])
            self.assertEqual(400, get(cursor=cursor)[0])
            runtime.scope = self.scope
            self.assertEqual("NOT_FOUND", get(report_id="foreign-format")[1]["status"])
            self.assertEqual(400, get(path="/private/future-capture")[0])

            insert_stored_entry(("d-digest-mismatch", future[1], "0" * 64), self.scope)
            for options in ({}, {"report_id": "d-digest-mismatch"}):
                status, invalid = get(**options)
                self.assertEqual((200, "UNAVAILABLE", [], None),
                                 (status, invalid["status"], invalid["reports"], invalid["nextCursor"]))
                self.assertNotIn("reasonCodes", invalid)
                self.assertNotIn("comparisonDiagnostics", invalid)

    def test_real_server_detail_pagination_and_revocation(self):
        with TemporaryDirectory() as directory:
            entries, _ = _comparison_entries(Path(directory), self.scope)
            self.assertEqual(len(entries), self.writer.register(TRACE_ID, self.scope, entries))
        runtime = _SelectedRuntime(self.scope)
        workspace = TraceIntegrityWorkspace(runtime, history={(self.scope["tenant"], self.scope["sourceId"]): self.reader})
        with _consumer(workspace, loopback=True) as get:
            status, first = get(limit=4)
            self.assertEqual((200, "AVAILABLE", [entry[0] for entry in entries[:4]]),
                             (status, first["status"], [record["id"] for record in first["reports"]]))
            cursor = first["nextCursor"]
            self.assertTrue(cursor)
            self.assertEqual("MISMATCH", get(report_id="a-changed")[1]["reports"][0]["result"])
            status, last = get(limit=1, cursor=cursor)
            self.assertEqual((200, "UNAVAILABLE", [], None),
                             (status, last["status"], last["reports"], last["nextCursor"]))
            diagnostic, = last["comparisonDiagnostics"]
            self.assertEqual(["INVALID_DESCRIPTOR_VALUE"], diagnostic["reasons"])
            self.assertEqual(last, get(report_id="e-window")[1])
            self.assertEqual(400, get(report_id="e-window", path="/private/capture")[0])
            runtime.scope = {**self.scope, "snapshot": {**self.scope["snapshot"], "runId": "foreign-run"}}
            self.assertEqual(400, get(cursor=cursor)[0])
            self.assertEqual("NOT_FOUND", get(report_id="e-window")[1]["status"])
            runtime.scope = self.scope
            with fixtures.psycopg.connect(self.dsn) as conn:
                fixtures.revoke_history_access(conn, schema=self.schema, role=self.read_role)
            for options in ({}, {"cursor": cursor}, {"report_id": "a-changed"}, {"report_id": "e-window"}):
                status, revoked = get(**options)
                self.assertEqual((200, "UNAVAILABLE", [], None),
                                 (status, revoked["status"], revoked["reports"], revoked["nextCursor"]))
                self.assertNotIn("comparisonDiagnostics", revoked)
            self.assertEqual("UNVERIFIED", get(route="runtime-trace")[1]["trace"]["historicalIntegrity"])
        with fixtures.psycopg.connect(self.dsn) as conn:
            table = fixtures.sql.Identifier(self.schema, "reports")
            self.assertEqual(len(entries), conn.execute(fixtures.sql.SQL("SELECT count(*) FROM {}").format(table)).fetchone()[0])


if __name__ == "__main__":
    unittest.main()
