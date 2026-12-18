"""Behavioral tests for immutable selection, safe HTTP boundaries and real SQL reads."""
import copy
import http.client
import json
import os
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import psycopg

from jjamtong.platform.evidence.contracts import GraphResult, VersionMismatch, prepare
from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
from jjamtong.platform.evidence.test_contracts import method, reference, rehash, sample
from .server import WorkspaceServer
from .service import EvidenceWorkspace, PostgresCatalog, bounded_int


def params(index):
    return {"run_id": index["analysisRunId"], "index_sha256": index["indexSha256"]}


def captured(index):
    identity = dict(index["buildIdentity"], configSha256="c" * 64)
    return {"collectionReasons": [], "spans": [
        {"traceId": "1" * 32, "spanId": "2" * 16, "parentSpanId": "9" * 16,
         "resource": identity, "class": "fixture.Board", "method": "entry", "links": [],
         "startTimeUnixNano": 1794000000000000001, "endTimeUnixNano": "1794000000000000011", "error": False},
        {"traceId": "1" * 32, "spanId": "3" * 16, "parentSpanId": "2" * 16,
         "resource": identity, "class": "fixture.Board", "method": "validate", "links": [],
         "startTimeUnixNano": "bad", "endTimeUnixNano": True, "error": True}]}


def method_trace_params(index, selected, analyzer="wala", **paging):
    return dict(params(index), analyzer=analyzer, **selected, **paging)


def method_span(index, selected, trace, span):
    return {"traceId": f"{trace:032x}", "spanId": f"{span:016x}", "parentSpanId": None,
            "resource": dict(index["buildIdentity"], configSha256="c" * 64),
            "class": selected["class"], "method": selected["name"], "links": [],
            "startTimeUnixNano": "1794000000000000001", "endTimeUnixNano": "1794000000000000011",
            "error": False}


class MemoryStore:
    def __init__(self, *indices):
        self.indices = {index["analysisRunId"]: index for index in indices}
        self.requests = []

    def load(self, ref):
        self.requests.append(ref)
        index = self.indices.get(ref.run_id)
        if index is not None and index["indexSha256"] != ref.index_sha256:
            raise VersionMismatch("Wrong hash must not choose another version")
        return copy.deepcopy(index)

    def walk(self, request):
        coverage = prepare(self.indices[request.ref.run_id])[request.analyzer]["coverage"]
        return GraphResult(request, "PARTIAL", [list(request.root)], [], ["NODE_LIMIT"], coverage)


class EmptyCatalog:
    def snapshots(self, tenant, limit, offset):
        return {"snapshots": [], "limit": limit, "offset": offset, "hasMore": False, "order": "run-id-desc"}


class StoredTraceReader:
    def query_traces(self, tenant, source, ref, limit, offset):
        return {"traces": [{"traceId": "1" * 32, "spanRecords": 1}], "hasMore": False,
                "offset": offset, "limit": limit, "source": {"sourceId": source, "freshness": "CURRENT", "reasons": []}}

    def query_trace(self, tenant, source, ref, trace_id):
        return {"status": "OBSERVED", "traceId": trace_id, "analysisRunId": ref.run_id,
                "indexSha256": ref.index_sha256, "source": {"sourceId": source, "freshness": "CURRENT", "reasons": []},
                "spans": []}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.index = sample()
        extra = method("validate", "(I)V")
        self.index["methods"].append(extra)
        for tool in self.index["staticEvidence"].values():
            tool["methods"].append(extra)
        self.index = rehash(self.index)
        self.other = sample("run-b", "build-b")
        self.store = MemoryStore(self.index, self.other)
        self.workspace = EvidenceWorkspace(self.store, "one-team", EmptyCatalog(), captured(self.index), "c" * 64)

    def test_snapshot_exposes_identity_and_limits_without_source_payload(self):
        result = self.workspace.snapshot(params(self.index))
        self.assertEqual("build-a", result["buildIdentity"]["build"])
        self.assertEqual(4, result["coverage"]["wala"]["inventoryMethods"])
        self.assertEqual({"ref", "buildIdentity", "schema", "analysisConfigSha256", "coverage", "sourceLimitationCount",
                          "limitations", "identityAssurance"}, set(result))

    def test_imported_diagnostic_prose_is_not_projected_to_browser(self):
        index = copy.deepcopy(self.index)
        index["limitations"] = ["analyzer diagnostic password=SECRET"]
        index["identityAssurance"] = "importer token=SECRET"
        rehash(index)
        self.store.indices[index["analysisRunId"]] = index
        result = self.workspace.snapshot(params(index))
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertEqual(1, result["sourceLimitationCount"])

    def test_exact_ref_is_required_and_never_replaced(self):
        with self.assertRaises(KeyError):
            self.workspace.snapshot({"run_id": "latest"})
        with self.assertRaises(VersionMismatch):
            self.workspace.snapshot(dict(params(self.index), index_sha256="f" * 64))
        missing = dict(params(self.index), run_id="not-collected")
        self.assertEqual("HISTORY_NOT_COLLECTED", self.workspace.graph(dict(
            missing, analyzer="wala", module="board", **{"class": "fixture.Board"}, name="entry", descriptor="()V"))["reasons"][0])
        self.assertTrue(all(ref.tenant == "one-team" for ref in self.store.requests))

    def test_search_keeps_overloads_and_analyzers_separate_with_paging(self):
        result = self.workspace.methods(dict(params(self.index), analyzer="wala", q="VALIDATE", limit="1"))
        self.assertEqual(2, result["total"])
        self.assertTrue(result["hasMore"])
        page2 = self.workspace.methods(dict(params(self.index), analyzer="wala", q="validate", limit="1", offset="1"))
        self.assertNotEqual(result["methods"][0][3], page2["methods"][0][3])
        no_result = self.workspace.methods(dict(params(self.index), analyzer="javaparser", q="' OR 1=1 --"))
        self.assertEqual([], no_result["methods"])
        with self.assertRaises(ValueError):
            self.workspace.methods(dict(params(self.index), analyzer="combined"))

    def test_graph_budget_and_partial_reason_survive_adapter(self):
        query = dict(params(self.index), analyzer="wala", module="board", **{"class": "fixture.Board"},
                     name="entry", descriptor="()V", nodes="1")
        result = self.workspace.graph(query)
        self.assertEqual(["NODE_LIMIT"], result["reasons"])
        self.assertEqual(1, result["request"]["max_nodes"])
        for field, value in (("nodes", "201"), ("edges", "501"), ("depth", "13")):
            with self.assertRaises(ValueError):
                self.workspace.graph(dict(query, **{field: value}))

    def test_trace_preserves_precision_unresolved_and_uncollected_parent(self):
        result = self.workspace.trace(dict(params(self.index), trace_id="1" * 32))
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual("1794000000000000001", result["spans"][0]["startTimeUnixNano"])
        unresolved = result["spans"][1]
        self.assertEqual("UNRESOLVED_CODE_SYMBOL", unresolved["symbolStatus"])
        self.assertEqual(2, len(unresolved["symbolCandidates"]))
        self.assertIsNone(unresolved["startTimeUnixNano"])
        self.assertIsNone(unresolved["endTimeUnixNano"])
        self.assertIn("INVALID_SPAN_TIMESTAMP", result["collectionReasons"])
        self.assertIn("PARENT_EXTERNAL_OR_NOT_COLLECTED", result["collectionReasons"])
        self.assertEqual(2, self.workspace.traces({})["traces"][0]["spanRecords"])

    def test_reversed_or_missing_time_cannot_claim_valid_observation(self):
        for start, end in ((2, 1), (None, 2), (True, 2)):
            collection = captured(self.index)
            collection["spans"] = collection["spans"][:1]
            collection["spans"][0].update(parentSpanId=None, startTimeUnixNano=start, endTimeUnixNano=end)
            workspace = EvidenceWorkspace(self.store, "one-team", EmptyCatalog(), collection, "c" * 64)
            result = workspace.trace(dict(params(self.index), trace_id="1" * 32))
            self.assertEqual("PARTIAL", result["status"])
            self.assertEqual(["INVALID_SPAN_TIMESTAMP"], result["collectionReasons"])
            self.assertIsNone(result["spans"][0]["startTimeUnixNano"])
            self.assertIsNone(result["spans"][0]["endTimeUnixNano"])

    def test_wrong_build_does_not_link_or_guess_a_method(self):
        result = self.workspace.trace(dict(params(self.other), trace_id="1" * 32))
        self.assertEqual("MISMATCH", result["status"])
        self.assertEqual([], result["spans"])
        self.assertEqual(2, len(result["rejected"]))

    def test_no_capture_and_unknown_fields_are_explicit(self):
        blank = EvidenceWorkspace(self.store, "one-team", EmptyCatalog())
        self.assertEqual("not-configured", blank.traces({})["source"])
        self.assertEqual("TRACE_CAPTURE_NOT_CONFIGURED", blank.trace(dict(params(self.index), trace_id="1" * 32))["reason"])
        for query in ({"tenant": "other-team"}, {"path": "/private/file"}):
            with self.assertRaises(ValueError):
                self.workspace.traces(query)
        for value in ("-1", "0", "1.5", "00000001", "999999"):
            with self.assertRaises(ValueError):
                bounded_int(value, 1, 200)

    def test_stored_traces_require_an_exact_analysis_and_keep_its_identity(self):
        workspace = EvidenceWorkspace(self.store, "one-team", EmptyCatalog(), trace_store=StoredTraceReader(),
                                      trace_source_id="actual-log")
        self.assertEqual("stored-ingest", workspace.context({})["traceSource"])
        listed = workspace.traces(params(self.index))
        self.assertEqual("actual-log", listed["source"]["sourceId"])
        trace = workspace.trace(dict(params(self.index), trace_id="1" * 32))
        self.assertEqual(self.index["analysisRunId"], trace["analysisRunId"])
        with self.assertRaises(KeyError):
            workspace.traces({})


class MethodTraceTests(unittest.TestCase):
    def setUp(self):
        self.index = sample("rate-normalization-v1", "exchange-build")
        self.index["buildIdentity"].update(repository="synthetic:currency/analytics", revision="epoch-42",
                                           module="pricing-engine", artifactSha256="8" * 64)
        self.selected = {"module": "pricing-engine", "class": "org.sample.fx.CurrencyRates",
                         "name": "normalize", "descriptor": "(Ljava/math/BigDecimal;)V"}
        self.index["methods"] = [self.selected]
        for inventory in self.index["staticEvidence"].values():
            inventory.update(methods=[self.selected], calls=[])
        rehash(self.index)
        self.store = MemoryStore(self.index)

    def query(self, *spans, collection_reasons=(), **overrides):
        collection = {"spans": list(spans), "collectionReasons": list(collection_reasons)}
        workspace = EvidenceWorkspace(self.store, "finance-team", EmptyCatalog(), collection, "c" * 64)
        return workspace.method_traces(dict(method_trace_params(self.index, self.selected), **overrides))

    def assert_unlinked(self, result, status, reason, *spans):
        self.assertEqual(status, result["status"])
        self.assertIn(reason, result["reasons"])
        self.assertEqual([], result["traces"])
        self.assertFalse(result["hasMore"])
        for span in spans:
            for field in ("traceId", "spanId"):
                self.assertNotIn(span[field], json.dumps(result))

    def test_exact_trace_ids_sorted_and_paginated_after_deduplication(self):
        high = method_span(self.index, self.selected, 0xD2, 0xA1)
        low = method_span(self.index, self.selected, 0xF, 0xA1)
        other_span = method_span(self.index, self.selected, 0xD2, 0xA2)
        different_symbol = dict(low, traceId="a" * 32, **{"class": "org.sample.other.CurrencyRates"})
        different_symbol_name = dict(low, traceId="b" * 32, method="nonMatching")
        spans = (high, low, copy.deepcopy(high), other_span, different_symbol, different_symbol_name)

        first = self.query(*spans, limit="1")
        second = self.query(*spans, limit="1", offset="1")
        exhausted = self.query(*spans, offset="2")
        self.assertEqual(("MATCHED", True, 0, 1, "startup-file-capture"),
                         tuple(first[key] for key in ("status", "hasMore", "offset", "limit", "source")))
        self.assertEqual([{"traceId": low["traceId"], "matchingSpanRecords": 1}], first["traces"])
        self.assertEqual([{"traceId": high["traceId"], "matchingSpanRecords": 2}], second["traces"])
        self.assertFalse(second["hasMore"])
        self.assertEqual(([], False, 2, 50), tuple(exhausted[key] for key in ("traces", "hasMore", "offset", "limit")))
        self.assertTrue(all(ref.tenant == "finance-team" for ref in self.store.requests))

    def test_candidate_cap_keeps_last_deliverable_page_terminal(self):
        spans = [method_span(self.index, self.selected, trace, 1) for trace in range(10001, 0, -1)]
        page = self.query(*spans, offset="9999", limit="20")
        self.assertEqual("PARTIAL", page["status"])
        self.assertIn("TRACE_CANDIDATE_LIMIT", page["reasons"])
        self.assertEqual([{"traceId": f"{10000:032x}", "matchingSpanRecords": 1}], page["traces"])
        self.assertFalse(page["hasMore"])
        exhausted = self.query(*spans, offset="10000", limit="20")
        self.assertEqual(([], False), (exhausted["traces"], exhausted["hasMore"]))
        self.assertIn("TRACE_CANDIDATE_LIMIT", exhausted["reasons"])

    def test_conflicting_replays_exclude_trace_from_candidates(self):
        valid = method_span(self.index, self.selected, 0x21, 0x31)
        disputed = method_span(self.index, self.selected, 0x41, 0x51)
        replay = dict(disputed, method="differentName")
        result = self.query(valid, disputed, replay)
        self.assertEqual("PARTIAL", result["status"])
        self.assertIn("CONFLICTING_SPAN_REPLAY", result["reasons"])
        self.assertEqual([{"traceId": valid["traceId"], "matchingSpanRecords": 1}], result["traces"])
        self.assertNotIn(disputed["traceId"], json.dumps(result))
        self.assert_unlinked(self.query(replay, disputed), "UNRESOLVED", "CONFLICTING_SPAN_REPLAY", disputed)

    def test_selection_needs_exact_method_and_overload_check_crosses_analyzers(self):
        overload = dict(self.selected, descriptor="(J)V")
        self.index["methods"].append(overload)
        self.index["staticEvidence"]["javaparser"]["methods"].append(overload)
        rehash(self.index)
        span = method_span(self.index, self.selected, 0x17, 0x25)

        for analyzer, descriptor, reason in (
            ("wala", self.selected["descriptor"], "AMBIGUOUS_CODE_SYMBOL"),
            ("javaparser", overload["descriptor"], "AMBIGUOUS_CODE_SYMBOL"),
            ("wala", overload["descriptor"], "METHOD_NOT_INDEXED"),
            ("javaparser", "()I", "METHOD_NOT_INDEXED"),
        ):
            with self.subTest(analyzer=analyzer, descriptor=descriptor):
                self.assert_unlinked(self.query(span, analyzer=analyzer, descriptor=descriptor),
                                     "UNRESOLVED", reason, span)
        self.assert_unlinked(self.query(span, module="nearby-module"), "UNRESOLVED", "METHOD_NOT_INDEXED", span)

    def test_rejected_version_config_and_missing_identity_do_not_expose_ids(self):
        span = method_span(self.index, self.selected, 0x35, 0x61)
        for field, value, reason in (
            ("repository", "synthetic:another/repository", "BUILD_IDENTITY_MISMATCH"),
            ("revision", "epoch-41", "BUILD_IDENTITY_MISMATCH"),
            ("build", "another-build", "BUILD_IDENTITY_MISMATCH"),
            ("module", "another-module", "BUILD_IDENTITY_MISMATCH"),
            ("artifactSha256", "9" * 64, "BUILD_IDENTITY_MISMATCH"),
            ("configSha256", self.index["configSha256"], "TELEMETRY_CONFIG_MISMATCH"),
        ):
            with self.subTest(field=field):
                rejected = dict(span, resource=dict(span["resource"], **{field: value}))
                self.assert_unlinked(self.query(rejected), "MISMATCH", reason, rejected)
                result = self.query(rejected, collection_reasons=("OUTPUT_BYTE_LIMIT",))
                self.assert_unlinked(result, "UNRESOLVED", "OUTPUT_BYTE_LIMIT", rejected)

        missing_identity = copy.deepcopy(span)
        missing_identity["resource"].pop("module")
        self.assert_unlinked(self.query(missing_identity), "UNRESOLVED", "MISSING_BUILD_IDENTITY", missing_identity)

        for label, fields in (("absent", {}), ("invalid digest", {"configSha256": "not-a-digest"}),
                              ("invalid type", {"configSha256": 42})):
            with self.subTest(capture_config=label):
                unknown = dict(span, resource=dict(self.index["buildIdentity"], **fields))
                result = self.query(unknown)
                self.assert_unlinked(result, "UNRESOLVED", "MISSING_CAPTURE_TELEMETRY_CONFIG", unknown)
                self.assertNotIn("TELEMETRY_CONFIG_MISMATCH", result["reasons"])

    def test_empty_and_incomplete_captures_remain_distinct(self):
        span = method_span(self.index, self.selected, 0x71, 0x51)
        unrelated = dict(span, method="differentName")
        self.assert_unlinked(self.query(unrelated), "EMPTY", "NO_MATCHING_SPANS", unrelated)
        self.assert_unlinked(self.query(unrelated, collection_reasons=("OUTPUT_BYTE_LIMIT",)),
                             "UNRESOLVED", "OUTPUT_BYTE_LIMIT", unrelated)
        result = self.query(span, collection_reasons=("OUTPUT_BYTE_LIMIT",))
        self.assertEqual("PARTIAL", result["status"])
        self.assertIn("OUTPUT_BYTE_LIMIT", result["reasons"])
        self.assertEqual([{"traceId": span["traceId"], "matchingSpanRecords": 1}], result["traces"])


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = sample()
        cls.workspace = EvidenceWorkspace(MemoryStore(cls.index), "one-team", EmptyCatalog())
        cls.server = WorkspaceServer(cls.workspace, 0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def request(self, path, method="GET", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_real_http_read_projection_and_security_headers(self):
        status, headers, body = self.request("/api/snapshot?" + urlencode(params(self.index)))
        self.assertEqual(200, status)
        self.assertEqual("local-read-only", headers["X-JJAM-TONG-Evidence-Mode"])
        self.assertEqual("no-store", headers["Cache-Control"])
        self.assertEqual("nosniff", headers["X-Content-Type-Options"])
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual("build-a", json.loads(body)["buildIdentity"]["build"])

    def test_platform_and_preserved_demo_keep_data_and_csp_separate(self):
        status, headers, body = self.request("/")
        self.assertEqual(200, status)
        self.assertIn(b'/prototype.css', body)
        self.assertIn(b'/app.js', body)
        self.assertNotIn(b'/prototype.js', body)
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        status, headers, body = self.request("/demo")
        self.assertEqual(200, status)
        self.assertIn(b'/prototype.js', body)
        self.assertNotIn(b'src="/app.js"', body)
        self.assertIn("connect-src 'none'", headers["Content-Security-Policy"])
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertIn("style-src 'self' 'unsafe-inline'", headers["Content-Security-Policy"])
        for path in ("/prototype.css", "/prototype.js", "/platform.js", "/demo-entry.js"):
            self.assertEqual(200, self.request(path)[0])

    def test_rebinding_cross_origin_and_cross_site_fetch_are_blocked(self):
        for headers in ({"Host": "attacker.invalid"}, {"Origin": "https://attacker.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(403, self.request("/api/context", headers=headers)[0])

    def test_no_http_write_or_filesystem_endpoint(self):
        for method_name in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            self.assertEqual(405, self.request("/api/snapshot", method_name)[0])
        for path in ("/../.local/private.log", "/static/../../AGENTS.md", "/api/publish", "/api/initialize"):
            self.assertEqual(404, self.request(path)[0])

    def test_duplicate_tenant_extra_and_oversized_queries_are_rejected(self):
        for path in ("/api/snapshots?limit=1&limit=2", "/api/snapshots?tenant=other",
                     "/api/snapshots?offset=10001", "/api/graph?run_id=latest",
                     "/api/methods?q=" + "a" * 8200):
            self.assertEqual(400, self.request(path)[0])

    def test_hash_conflict_and_missing_history_remain_distinct(self):
        bad = dict(params(self.index), index_sha256="f" * 64)
        self.assertEqual(409, self.request("/api/snapshot?" + urlencode(bad))[0])
        missing = dict(params(self.index), run_id="no-such-run")
        self.assertEqual(404, self.request("/api/snapshot?" + urlencode(missing))[0])

    def test_method_traces_http_exact_selection_capture_source_and_budgets(self):
        query = method_trace_params(self.index, method("entry"))
        route = "/api/method-traces?"
        status, headers, body = self.request(route + urlencode(dict(query, limit="100", offset="10000")))
        self.assertEqual(200, status, body)
        self.assertEqual("no-store", headers["Cache-Control"])
        result = json.loads(body)
        self.assertEqual(("UNRESOLVED", "not-configured", [], False, 10000, 100),
                         tuple(result[key] for key in ("status", "source", "traces", "hasMore", "offset", "limit")))
        self.assertIn("TRACE_CAPTURE_NOT_CONFIGURED", result["reasons"])
        for change, code, error in (
            ({"index_sha256": "f" * 64}, 409, "VERSION_MISMATCH"),
            ({"run_id": "missing-run"}, 404, "HISTORY_NOT_COLLECTED"),
            ({"analyzer": "combined"}, 400, "INVALID_QUERY"),
            ({"tenant": "another-team"}, 400, "INVALID_QUERY"),
            ({"limit": "0"}, 400, "INVALID_QUERY"),
            ({"limit": "101"}, 400, "INVALID_QUERY"),
            ({"offset": "10001"}, 400, "INVALID_QUERY"),
        ):
            with self.subTest(change=change):
                status, _, body = self.request(route + urlencode(dict(query, **change)))
                self.assertEqual((code, error), (status, json.loads(body)["error"]))
        for field in query:
            incomplete = {key: value for key, value in query.items() if key != field}
            with self.subTest(missing=field):
                self.assertEqual(400, self.request(route + urlencode(incomplete))[0])
        self.assertEqual(400, self.request(route + urlencode(query) + "&limit=1&limit=2")[0])
        self.assertEqual(405, self.request(route + urlencode(query), "POST")[0])

    def test_method_traces_http_matching_row_opens_existing_trace_detail(self):
        selected = method("entry")
        matching = method_span(self.index, selected, 0x53, 0x16)
        rejected = method_span(self.index, selected, 0x10, 0x91)
        rejected["resource"]["repository"] = "synthetic:unrelated"
        collection = {"collectionReasons": [], "spans": [rejected, matching, copy.deepcopy(matching)]}
        workspace = EvidenceWorkspace(self.workspace.store, "one-team", EmptyCatalog(), collection, "c" * 64)
        with patch.object(self.server, "workspace", workspace):
            status, _, body = self.request("/api/method-traces?" + urlencode(method_trace_params(self.index, selected)))
            self.assertEqual(200, status, body)
            self.assertNotIn(rejected["traceId"].encode(), body)
            self.assertNotIn(rejected["spanId"].encode(), body)
            result = json.loads(body)
            self.assertEqual([{"traceId": matching["traceId"], "matchingSpanRecords": 1}], result["traces"])
            trace_query = dict(params(self.index), trace_id=result["traces"][0]["traceId"])
            status, _, body = self.request("/api/trace?" + urlencode(trace_query))
            self.assertEqual(200, status, body)
            trace = json.loads(body)
            self.assertEqual("OBSERVED", trace["status"])
            self.assertEqual(self.index["indexSha256"], trace["indexSha256"])
            self.assertEqual([matching["spanId"]], [span["spanId"] for span in trace["spans"]])

    def test_database_failure_is_safe_and_does_not_leak_credentials(self):
        with patch.object(self.workspace.store, "load", side_effect=psycopg.OperationalError("SECRET_DSN_PASSWORD")):
            status, _, body = self.request("/api/snapshot?" + urlencode(params(self.index)))
        self.assertEqual(503, status)
        self.assertNotIn(b"SECRET", body)
        self.assertEqual("DATABASE_UNAVAILABLE", json.loads(body)["error"])

    def test_database_denial_does_not_look_like_outage_or_reveal_database_details(self):
        for error in (psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidAuthorizationSpecification,
                      psycopg.errors.InvalidPassword):
            with self.subTest(error=error), patch.object(self.workspace.store, "load",
                                                         side_effect=error("PRIVATE_TABLE")):
                status, _, body = self.request("/api/snapshot?" + urlencode(params(self.index)))
                self.assertEqual(403, status)
                self.assertEqual("ACCESS_DENIED", json.loads(body)["error"])
                self.assertNotIn(b"PRIVATE_TABLE", body)

    def test_server_capacity_is_bounded_and_specific_to_each_instance(self):
        self.assertEqual(16, self.server.max_concurrent_requests)
        self.assertGreaterEqual(self.server.request_queue_size, self.server.max_concurrent_requests)
        for capacity in (1, 8):
            with self.subTest(capacity=capacity), WorkspaceServer(
                    self.workspace, 0, max_concurrent_requests=capacity) as server:
                self.assertEqual(capacity, server.max_concurrent_requests)
                for _ in range(capacity):
                    self.assertTrue(server.slots.acquire(blocking=False))
                self.assertFalse(server.slots.acquire(blocking=False))
                self.assertEqual(200, self.request("/api/context")[0])
        for invalid in (0, -1, True, 3.5, "8", 17, None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                with WorkspaceServer(self.workspace, 0, max_concurrent_requests=invalid):
                    self.fail("Invalid request limit accepted")

    def test_http_capacity_limit_rejects_excess_and_recovers(self):
        acquired = 0
        try:
            for _ in range(self.server.max_concurrent_requests):
                self.assertTrue(self.server.slots.acquire(timeout=1))
                acquired += 1
            with patch.object(self.server, "query_contract", "test-version"):
                status, headers, body = self.request("/api/context")
            self.assertEqual(503, status)
            self.assertEqual("test-version", headers["X-JJAM-TONG-Query-Contract"])
            self.assertEqual("local-read-only", headers["X-JJAM-TONG-Evidence-Mode"])
            self.assertEqual("no-store", headers["Cache-Control"])
            self.assertEqual("application/json; charset=utf-8", headers["Content-Type"])
            self.assertEqual("WORKSPACE_BUSY", json.loads(body)["error"])
            self.assertIn("다시", json.loads(body)["message"])
        finally:
            for _ in range(acquired):
                self.server.slots.release()
        self.assertEqual(200, self.request("/api/context")[0])


@unittest.skipUnless(os.environ.get("JJAMTONG_EVIDENCE_DSN"), "Explicit local DB DSN required")
class PostgresWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.store = PostgresEvidenceStore(os.environ["JJAMTONG_EVIDENCE_DSN"])
        self.tenant = "web-test-" + uuid4().hex
        self.first, self.second = sample(), sample("run-b", "build-b")
        self.store.publish(self.tenant, self.first)
        self.store.publish(self.tenant, self.second)
        self.workspace = EvidenceWorkspace(self.store, self.tenant, collection=captured(self.first), telemetry_config="c" * 64)

    def tearDown(self):
        with self.store._connect() as conn:
            for table in ("call", "method", "analysis"):
                conn.execute("DELETE FROM jjamtong_evidence_v1." + table + " WHERE tenant_id=%s", (self.tenant,))

    def test_catalog_is_scoped_bounded_and_explicitly_lexical(self):
        first = self.workspace.snapshots({"limit": "1"})
        self.assertEqual("run-b", first["snapshots"][0]["ref"]["run_id"])
        self.assertEqual(self.tenant, first["snapshots"][0]["ref"]["tenant"])
        self.assertTrue(first["hasMore"])
        self.assertEqual("run-id-desc", first["order"])
        second = self.workspace.snapshots({"limit": "1", "offset": "1"})
        self.assertEqual("run-a", second["snapshots"][0]["ref"]["run_id"])
        self.assertFalse(second["hasMore"])
        self.assertEqual([], self.workspace.snapshots({"offset": "2"})["snapshots"])

    def test_graph_diagnostics_follow_selected_method_and_version(self):
        index = sample("diagnostic-run", "build-c")
        tool = index["staticEvidence"]["wala"]
        tool["unresolved"] = [{"caller": method("entry"), "target": method("missing"),
                               "reason": "no-included-CHA-target", "failureType": "internal-only"}]
        self.store.publish(self.tenant, rehash(index))
        graph = dict(params(index), analyzer="wala", **method("entry"))
        selected = self.workspace.graph(graph)
        self.assertEqual(selected["status"], "PARTIAL")
        self.assertEqual(selected["diagnostics"]["selected"], 1)
        self.assertEqual(selected["diagnostics"]["items"][0]["target"][2], "missing")
        self.assertNotIn("internal-only", json.dumps(selected))
        other = self.workspace.graph(dict(graph, name="query"))
        self.assertEqual(other["status"], "STATIC_CANDIDATES")
        self.assertEqual(other["diagnostics"]["outside"], 1)
        self.assertEqual(other["coverage"]["unresolved"], 1)
        earlier = self.workspace.graph({**graph, **params(self.first)})
        self.assertEqual(earlier["diagnostics"]["selected"], 0)
        with self.assertRaises(VersionMismatch):
            self.workspace.graph(dict(graph, index_sha256=self.first["indexSha256"]))

    def test_real_graph_trace_and_old_version_survive_reading_new_build(self):
        graph = dict(params(self.first), analyzer="wala", module="board", **{"class": "fixture.Board"},
                     name="entry", descriptor="()V")
        self.assertEqual(3, len(self.workspace.graph(graph)["methods"]))
        self.assertEqual("build-b", self.workspace.snapshot(params(self.second))["buildIdentity"]["build"])
        old = self.workspace.trace(dict(params(self.first), trace_id="1" * 32))
        wrong = self.workspace.trace(dict(params(self.second), trace_id="1" * 32))
        self.assertEqual("PARTIAL", old["status"])
        self.assertEqual("MISMATCH", wrong["status"])
        self.assertEqual([], wrong["spans"])
        self.assertEqual(3, len(self.workspace.graph(graph)["methods"]))
        self.assertEqual(self.first, self.store.load(reference(self.first, self.tenant)))

    def test_method_trace_reads_exact_persisted_versions(self):
        selected = method("entry")
        capture = {"collectionReasons": [], "spans": [method_span(self.first, selected, 0x53, 0x16)]}
        workspace = EvidenceWorkspace(self.store, self.tenant, collection=capture, telemetry_config="c" * 64)
        old = workspace.method_traces(method_trace_params(self.first, selected))
        newer = workspace.method_traces(method_trace_params(self.second, selected))
        self.assertEqual("MATCHED", old["status"])
        self.assertEqual([{"traceId": f"{0x53:032x}", "matchingSpanRecords": 1}], old["traces"])
        self.assertEqual("MISMATCH", newer["status"])
        self.assertIn("BUILD_IDENTITY_MISMATCH", newer["reasons"])
        self.assertEqual([], newer["traces"])

    def test_corrupt_projection_is_rejected_even_in_catalog(self):
        with self.store._connect() as conn:
            conn.execute("UPDATE jjamtong_evidence_v1.analysis SET projection_sha256=%s "
                         "WHERE tenant_id=%s AND run_id=%s", ("f" * 64, self.tenant, "run-a"))
        with self.assertRaises(VersionMismatch):
            PostgresCatalog(self.store).snapshots(self.tenant, 50, 0)


if __name__ == "__main__":
    unittest.main()
