"""Synthetic local tests for the bounded trace-ingest contract."""
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.tools.method_evidence.evidence import read_otlp
from .ingest import MAX_LINE_BYTES, TraceIngest, _normalize_line


BUILD = {"repository": "local:synthetic", "revision": "rev-a", "build": "build-a",
         "module": "board", "artifactSha256": "a" * 64}
CONFIG = "c" * 64
TRACE = "1" * 32


def line(trace=TRACE, span="2" * 16, build=BUILD, config=CONFIG, method="entry", kind=None,
         http_method=None, http_route=None, extra_attrs=None):
    attrs = [{"key": "jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key),
              "value": {"stringValue": value}} for key, value in build.items()]
    attrs.append({"key": "jjamtong.config.sha256", "value": {"stringValue": config}})
    span_attrs = [{"key": "code.namespace", "value": {"stringValue": "fixture.Board"}},
                 {"key": "code.function", "value": {"stringValue": method}}]
    if http_method is not None:
        span_attrs.append({"key": "http.request.method", "value": {"stringValue": http_method}})
    if http_route is not None:
        span_attrs.append({"key": "http.route", "value": {"stringValue": http_route}})
    span_attrs.extend(extra_attrs or [])
    item = {"traceId": trace, "spanId": span, "startTimeUnixNano": "10", "endTimeUnixNano": "20",
            "attributes": span_attrs}
    if kind is not None:
        item["kind"] = kind
    message = {"resource": {"attributes": attrs}, "scopeSpans": [{"spans": [item]}]}
    return ("ResourceSpans " + json.dumps(message, separators=(",", ":")) + "\n").encode()


def message_from_line(raw=None):
    raw = raw or line()
    return json.loads(raw.decode().split(" ", 1)[1])


def encoded_message(message):
    return ("ResourceSpans " + json.dumps(message, separators=(",", ":")) + "\n").encode()


class NormalizationTests(unittest.TestCase):
    def test_supported_complete_message_matches_existing_reader(self):
        raw = line()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.log"
            path.write_bytes(raw)
            expected = read_otlp(path)["spans"]
        actual, reasons = _normalize_line(raw)
        self.assertEqual([], reasons)
        self.assertEqual(expected, [{key: value for key, value in actual[0].items()
                                    if key not in {"spanKind", "httpMethod", "httpRoute"}}])

    def test_retains_only_direct_valid_server_route_metadata(self):
        direct, reasons = _normalize_line(line(kind=2, http_method="POST", http_route="/posts/{postId}"))
        self.assertEqual([], reasons)
        self.assertEqual(("SERVER", "POST", "/posts/{postId}"),
                         (direct[0]["spanKind"], direct[0]["httpMethod"], direct[0]["httpRoute"]))
        legacy, _ = _normalize_line(line(kind="SPAN_KIND_SERVER", http_route="/legacy", extra_attrs=[
            {"key": "http.method", "value": {"stringValue": "GET"}},
        ]))
        self.assertEqual(("SERVER", "GET", "/legacy"),
                         (legacy[0]["spanKind"], legacy[0]["httpMethod"], legacy[0]["httpRoute"]))
        client, _ = _normalize_line(line(kind=3, http_method="POST", http_route="/posts"))
        inferred, _ = _normalize_line(line(kind=2, extra_attrs=[
            {"key": "http.request.method", "value": {"stringValue": "POST"}},
            {"key": "url.path", "value": {"stringValue": "/posts/123?token=no"}},
        ]))
        invalid, _ = _normalize_line(line(kind="SERVER", http_method="POST", http_route="https://host/posts"))
        self.assertEqual((None, None, None), (client[0]["spanKind"], client[0]["httpMethod"], client[0]["httpRoute"]))
        self.assertEqual((None, None, None), (inferred[0]["spanKind"], inferred[0]["httpMethod"], inferred[0]["httpRoute"]))
        self.assertEqual((None, None, None), (invalid[0]["spanKind"], invalid[0]["httpMethod"], invalid[0]["httpRoute"]))

    def test_rejects_malformed_json_shapes_without_throwing(self):
        cases = (
            ("INVALID_RESOURCE", lambda value: value.update(resource=[])),
            ("INVALID_RESOURCE_ATTRIBUTES", lambda value: value["resource"].update(attributes={}),),
            ("INVALID_SCOPE_SPANS", lambda value: value.update(scopeSpans={})),
            ("INVALID_SCOPE", lambda value: value.update(scopeSpans=["bad"])),
            ("INVALID_SPANS", lambda value: value["scopeSpans"][0].update(spans={})),
            ("INVALID_SPAN", lambda value: value["scopeSpans"][0].update(spans=["bad"])),
            ("INVALID_SPAN_ATTRIBUTES", lambda value: value["scopeSpans"][0]["spans"][0].update(attributes=["bad"])),
            ("INVALID_SPAN_ATTRIBUTES", lambda value: value["scopeSpans"][0]["spans"][0].update(
                attributes=[{"key": "missing-value"}])),
            ("INVALID_SPAN_LINKS", lambda value: value["scopeSpans"][0]["spans"][0].update(links=["bad"])),
            ("INVALID_SPAN_STATUS", lambda value: value["scopeSpans"][0]["spans"][0].update(status=[])),
        )
        for reason, mutate in cases:
            with self.subTest(reason=reason):
                message = message_from_line()
                mutate(message)
                self.assertEqual(([], [reason]), _normalize_line(encoded_message(message)))


@unittest.skipUnless(os.environ.get("JJAMTONG_EVIDENCE_DSN"), "Local PostgreSQL DSN not provided")
class IngestPostgresTests(unittest.TestCase):
    def setUp(self):
        from jjamtong.platform.evidence.test_contracts import sample
        self.dsn = os.environ["JJAMTONG_EVIDENCE_DSN"]
        self.tool = TraceIngest(self.dsn)
        self.tool.evidence.initialize()
        self.tool.initialize()
        self.tenant = "trace-test-" + uuid.uuid4().hex
        self.source = "synthetic-source"
        self.index = sample()
        self.tool.evidence.publish(self.tenant, self.index)
        self.ref = SnapshotRef(self.tenant, self.index["analysisRunId"], self.index["indexSha256"])
        self.directory = tempfile.TemporaryDirectory()
        self.log = Path(self.directory.name) / "synthetic.log"
        self.addCleanup(self.clean)

    def clean(self):
        self.directory.cleanup()
        with self.tool._connect() as conn:
            batches = [row[0] for row in conn.execute("SELECT batch_id FROM jjamtong_trace_v1.ingest_batch WHERE tenant_id=%s", (self.tenant,))]
            if batches:
                conn.execute("DELETE FROM jjamtong_trace_v1.outcome WHERE batch_id=ANY(%s)", (batches,))
                conn.execute("DELETE FROM jjamtong_trace_v1.observation WHERE batch_id=ANY(%s)", (batches,))
                conn.execute("DELETE FROM jjamtong_trace_v1.ingest_batch WHERE batch_id=ANY(%s)", (batches,))
            conn.execute("DELETE FROM jjamtong_trace_v1.trace_state WHERE tenant_id=%s", (self.tenant,))
            conn.execute("DELETE FROM jjamtong_trace_v1.source_cursor WHERE tenant_id=%s", (self.tenant,))
            for table in ("call", "method", "analysis"):
                conn.execute("DELETE FROM jjamtong_evidence_v1." + table + " WHERE tenant_id=%s", (self.tenant,))

    def ingest(self):
        return self.tool.ingest(self.tenant, self.source, self.log, self.ref, CONFIG)

    def test_foreign_link_with_same_span_id_is_not_a_local_parent(self):
        parent = "4" * 16
        message = message_from_line()
        message["scopeSpans"][0]["spans"][0].update(
            parentSpanId=parent, links=[{"traceId": "3" * 32, "spanId": parent}])
        self.log.write_bytes(encoded_message(message))
        self.assertEqual(1, self.ingest()["accepted"])
        result = self.tool.query_trace(self.tenant, self.source, self.ref, TRACE, max_spans=100)
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(["PARENT_EXTERNAL_OR_NOT_COLLECTED"], result["reasons"])
        self.assertEqual("external-or-not-collected", result["observedParents"][0]["parentState"])
        self.assertEqual("observed-span-parent", result["observedParents"][0]["relation"])
        self.assertEqual([{"relation": "observed-span-link", "sourceSpanId": "2" * 16,
                           "link": {"traceId": "3" * 32, "spanId": parent}}], result["observedSpanLinks"])

    def test_append_restart_incomplete_and_query(self):
        self.log.write_bytes(line()[:-1])
        partial = self.ingest()
        self.assertEqual("PARTIAL", partial["status"])
        self.assertIn("PARTIAL_FINAL_LINE", partial["reasons"])
        self.assertEqual(0, partial["nextOffset"])
        with self.log.open("ab") as stream: stream.write(b"\n")
        done = self.ingest()
        self.assertEqual(1, done["accepted"])
        reopened = TraceIngest(self.dsn)
        self.assertEqual(0, reopened.ingest(self.tenant, self.source, self.log, self.ref, CONFIG)["accepted"])
        result = reopened.query_trace(self.tenant, self.source, self.ref, TRACE)
        self.assertEqual("OBSERVED", result["status"])
        self.assertEqual("unique-name-resolved", result["spans"][0]["symbolStatus"])
        self.assertEqual("CURRENT", result["source"]["freshness"])
        listed = reopened.query_traces(self.tenant, self.source, self.ref)
        self.assertEqual([{"traceId": TRACE, "spanRecords": 1}], listed["traces"])
        self.assertEqual("CURRENT", listed["source"]["freshness"])
        self.assertEqual([], reopened.query_traces(self.tenant, "other-source", self.ref)["traces"])
        self.assertEqual("EMPTY", reopened.query_trace(self.tenant, "other-source", self.ref, TRACE)["status"])

    def test_duplicate_conflict_and_other_trace_is_not_poisoned(self):
        other = "3" * 32
        self.log.write_bytes(line() + line() + line(method="other") + line(trace=other, span="4" * 16))
        result = self.ingest()
        self.assertEqual((2, 1, 1), (result["accepted"], result["conflicts"], result["replayed"]))
        first = self.tool.query_trace(self.tenant, self.source, self.ref, TRACE)
        self.assertEqual("PARTIAL", first["status"])
        self.assertEqual(["2" * 16], first["conflictingSpanIds"])
        other_result = self.tool.query_trace(self.tenant, self.source, self.ref, other)
        self.assertEqual("OBSERVED", other_result["status"])

    def test_identical_span_and_conflict_are_isolated_per_source(self):
        source_a, source_b = "source-a", "source-b"
        log_a, log_b = Path(self.directory.name) / "source-a.log", Path(self.directory.name) / "source-b.log"
        log_a.write_bytes(line())
        log_b.write_bytes(line())
        first = self.tool.ingest(self.tenant, source_a, log_a, self.ref, CONFIG)
        second = self.tool.ingest(self.tenant, source_b, log_b, self.ref, CONFIG)
        self.assertEqual((1, 0, 0), (first["accepted"], first["replayed"], first["conflicts"]))
        self.assertEqual((1, 0, 0), (second["accepted"], second["replayed"], second["conflicts"]))
        self.assertEqual([{"traceId": TRACE, "spanRecords": 1}],
                         self.tool.query_traces(self.tenant, source_b, self.ref)["traces"])

        with log_b.open("ab") as stream:
            stream.write(line(method="other"))
        conflicted = self.tool.ingest(self.tenant, source_b, log_b, self.ref, CONFIG)
        self.assertEqual((0, 1), (conflicted["accepted"], conflicted["conflicts"]))
        self.assertEqual("OBSERVED", self.tool.query_trace(self.tenant, source_a, self.ref, TRACE)["status"])
        isolated = self.tool.query_trace(self.tenant, source_b, self.ref, TRACE)
        self.assertEqual("PARTIAL", isolated["status"])
        self.assertEqual(["2" * 16], isolated["conflictingSpanIds"])

    def test_legacy_source_state_migration_is_idempotent(self):
        """A legacy global state can retain both its observation and conflict sources."""
        schema = "trace_legacy_" + uuid.uuid4().hex
        tenant, run_id, index_sha256, trace_id = "legacy-tenant", "legacy-run", "f" * 64, "e" * 32
        source_a, source_b, span_id = "legacy-source-a", "legacy-source-b", "d" * 16
        schema_sql = Path(__file__).with_name("schema.sql").read_text().replace("jjamtong_trace_v1", schema)
        with self.tool._connect() as conn:
            conn.execute(f"CREATE SCHEMA {schema}")
            try:
                # Deliberately model the pre-source_id tables in an isolated
                # schema so the shared local trace data is never altered.
                conn.execute(f"""
                    CREATE TABLE {schema}.ingest_batch (
                        batch_id bigint PRIMARY KEY, tenant_id text NOT NULL,
                        source_id text NOT NULL, run_id text NOT NULL, index_sha256 text NOT NULL
                    );
                    CREATE TABLE {schema}.outcome (
                        batch_id bigint NOT NULL REFERENCES {schema}.ingest_batch,
                        ordinal integer NOT NULL, trace_id text, outcome text NOT NULL,
                        PRIMARY KEY (batch_id, ordinal)
                    );
                    CREATE TABLE {schema}.observation (
                        tenant_id text NOT NULL, run_id text NOT NULL, index_sha256 text NOT NULL,
                        trace_id text NOT NULL, span_id text NOT NULL, batch_id bigint NOT NULL
                            REFERENCES {schema}.ingest_batch,
                        PRIMARY KEY (tenant_id, run_id, index_sha256, trace_id, span_id)
                    );
                    CREATE TABLE {schema}.trace_state (
                        tenant_id text NOT NULL, run_id text NOT NULL, index_sha256 text NOT NULL,
                        trace_id text NOT NULL, partial_reasons jsonb NOT NULL,
                        conflicting_span_ids jsonb NOT NULL, updated_at timestamptz NOT NULL,
                        PRIMARY KEY (tenant_id, run_id, index_sha256, trace_id)
                    );
                """)
                conn.execute(
                    f"INSERT INTO {schema}.ingest_batch VALUES (1,%s,%s,%s,%s), (2,%s,%s,%s,%s)",
                    (tenant, source_a, run_id, index_sha256, tenant, source_b, run_id, index_sha256),
                )
                conn.execute(f"INSERT INTO {schema}.observation VALUES (%s,%s,%s,%s,%s,1)",
                             (tenant, run_id, index_sha256, trace_id, span_id))
                conn.execute(f"INSERT INTO {schema}.trace_state VALUES (%s,%s,%s,%s,%s,%s,clock_timestamp())",
                             (tenant, run_id, index_sha256, trace_id,
                              json.dumps(["LEGACY_PARTIAL"]), json.dumps([])))

                conn.execute(schema_sql)
                # A later source-B conflict creates its own state.  The next
                # initialization must not copy that row again from source A.
                conn.execute(f"INSERT INTO {schema}.outcome VALUES (2,0,%s,'CONFLICT')", (trace_id,))
                conn.execute(f"INSERT INTO {schema}.trace_state "
                             "(tenant_id,source_id,run_id,index_sha256,trace_id,partial_reasons,conflicting_span_ids,updated_at) "
                             "VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp())",
                             (tenant, source_b, run_id, index_sha256, trace_id,
                              json.dumps(["CONFLICTING_SPAN_REPLAY"]), json.dumps([span_id])))
                conn.execute(schema_sql)

                observations = conn.execute(
                    f"SELECT source_id,span_kind,http_method,http_route FROM {schema}.observation WHERE tenant_id=%s", (tenant,)
                ).fetchall()
                states = conn.execute(
                    f"SELECT source_id,partial_reasons,conflicting_span_ids FROM {schema}.trace_state "
                    "WHERE tenant_id=%s ORDER BY source_id", (tenant,)
                ).fetchall()
                self.assertEqual([(source_a, None, None, None)], observations)
                self.assertEqual([source_a, source_b], [row[0] for row in states])
                self.assertEqual(2, len(states))
                self.assertEqual(["LEGACY_PARTIAL"], states[0][1])
                self.assertEqual([], states[0][2])
                self.assertEqual(["CONFLICTING_SPAN_REPLAY"], states[1][1])
                self.assertEqual([span_id], states[1][2])
            finally:
                conn.execute(f"DROP SCHEMA {schema} CASCADE")

    def test_mismatch_missing_analysis_and_empty(self):
        changed = dict(BUILD, build="wrong")
        self.log.write_bytes(line(build=changed) + line(trace="3" * 32, span="4" * 16, config="d" * 64))
        rejected = self.ingest()
        self.assertEqual(2, rejected["rejected"])
        self.assertEqual("EMPTY", self.tool.query_trace(self.tenant, self.source, self.ref, TRACE)["status"])
        missing = SnapshotRef(self.tenant, "missing-run", "b" * 64)
        self.assertEqual(["MISSING_ANALYSIS"], self.tool.ingest(self.tenant, self.source, self.log, missing, CONFIG)["reasons"])

    def test_caps_rotation_truncation_and_rollback(self):
        self.log.write_bytes(b"x" * (MAX_LINE_BYTES + 1))
        capped = self.ingest()
        self.assertIn("PARTIAL_LINE_BYTE_LIMIT", capped["reasons"])
        self.log.unlink()
        self.log.write_bytes(line())
        rotated = self.ingest()
        self.assertIn("SOURCE_ROTATED", rotated["reasons"])
        with self.log.open("ab") as stream: stream.write(line(trace="7" * 32, span="8" * 16))
        self.ingest()
        self.log.write_bytes(line())
        truncated = self.ingest()
        self.assertIn("SOURCE_TRUNCATED", truncated["reasons"])
        self.log.write_bytes(line(trace="5" * 32, span="6" * 16))
        before = self.tool.query_trace(self.tenant, self.source, self.ref, "5" * 32)
        with patch.object(self.tool, "_before_commit", side_effect=RuntimeError("synthetic precommit failure")):
            with self.assertRaisesRegex(RuntimeError, "precommit"):
                self.ingest()
        after = self.tool.query_trace(self.tenant, self.source, self.ref, "5" * 32)
        self.assertEqual(before, after)

    def test_span_budget_commits_only_consumed_prefix_then_resumes(self):
        self.log.write_bytes(line() + line(trace="9" * 32, span="a" * 16))
        with patch("jjamtong.collectors.trace_ingest.ingest.MAX_BATCH_SPANS", 1):
            result = self.ingest()
        self.assertEqual((1, 0), (result["accepted"], result["rejected"]))
        self.assertIn("BATCH_SPAN_LIMIT", result["reasons"])
        self.assertEqual(len(line()), result['nextOffset'])
        self.assertEqual(1, result['completeLines'])
        self.assertEqual("EMPTY", self.tool.query_trace(self.tenant, self.source, self.ref, "9" * 32)["status"])
        result = self.ingest()
        self.assertEqual((1, 0), (result['accepted'], result['replayed']))
        self.assertNotIn('BATCH_SPAN_LIMIT', result['reasons'])
        self.assertEqual(self.log.stat().st_size, result['nextOffset'])

    def test_byte_budget_between_complete_records_resumes_without_modifying_raw(self):
        payload = line() + line(trace='9' * 32, span='a' * 16) + line(trace='b' * 32, span='c' * 16)
        self.log.write_bytes(payload)
        with patch('jjamtong.collectors.trace_ingest.ingest.MAX_BATCH_BYTES', len(line()) + 50):
            first = self.ingest()
            self.assertEqual(1, first['accepted'])
            self.assertEqual(len(line()), first['nextOffset'])
            self.assertIn('BATCH_BYTE_LIMIT', first['reasons'])
            self.assertNotIn('PARTIAL_FINAL_LINE', first['reasons'])
            second = self.ingest()
            self.assertEqual(1, second['accepted'])
            third = self.ingest()
            self.assertEqual(1, third['accepted'])
        self.assertEqual(payload, self.log.read_bytes())
        self.assertEqual(len(payload), third['nextOffset'])

    def test_single_record_span_limit_never_advances_cursor(self):
        item = message_from_line()
        item['scopeSpans'][0]['spans'].append(message_from_line(line(trace='9' * 32, span='a' * 16))['scopeSpans'][0]['spans'][0])
        self.log.write_bytes(encoded_message(item))
        with patch('jjamtong.collectors.trace_ingest.ingest.MAX_BATCH_SPANS', 1):
            result = self.ingest()
        self.assertEqual(0, result['nextOffset'])
        self.assertEqual(0, result['accepted'])
        self.assertIn('RECORD_SPAN_LIMIT', result['reasons'])
        self.assertEqual(2, self.ingest()['accepted'])

    def test_malformed_records_do_not_block_cursor_or_valid_replay(self):
        malformed = []
        for reason, mutate in (
            ("INVALID_SCOPE", lambda value: value.update(scopeSpans=["bad"])),
            ("INVALID_SPAN_LINKS", lambda value: value["scopeSpans"][0]["spans"][0].update(links=["bad"])),
            ("INVALID_SPAN_STATUS", lambda value: value["scopeSpans"][0]["spans"][0].update(status=[])),
        ):
            message = message_from_line()
            mutate(message)
            malformed.append((reason, encoded_message(message)))
        valid = line(trace="7" * 32, span="8" * 16)
        self.log.write_bytes(b"".join(raw for _, raw in malformed) + valid)

        first = self.ingest()
        self.assertEqual((1, len(malformed), self.log.stat().st_size),
                         (first["accepted"], first["rejected"], first["nextOffset"]))
        self.assertTrue(set(reason for reason, _ in malformed).issubset(first["reasons"]))
        self.assertEqual("PARTIAL", self.tool.query_trace(self.tenant, self.source, self.ref, "7" * 32)["status"])

        with self.log.open("ab") as stream:
            stream.write(valid)
        replay = self.ingest()
        self.assertEqual((0, 0, 1, self.log.stat().st_size),
                         (replay["accepted"], replay["rejected"], replay["replayed"], replay["nextOffset"]))

    def test_query_keeps_recovery_gap_after_a_clean_poll(self):
        self.log.write_bytes(line())
        self.ingest()
        # Keep the original inode alive so the replacement is unambiguously new.
        self.log.rename(self.log.with_suffix(".rotated"))
        self.log.write_bytes(line())
        self.assertIn("SOURCE_ROTATED", self.ingest()["reasons"])
        recovered = self.tool.query_trace(self.tenant, self.source, self.ref, TRACE)
        self.assertEqual("PARTIAL", recovered["source"]["freshness"])
        self.ingest()  # A quiet poll cannot prove the discarded source was complete.
        quiet = self.tool.query_trace(self.tenant, self.source, self.ref, TRACE)
        self.assertEqual("PARTIAL", quiet["status"])
        self.assertIn("SOURCE_ROTATED", quiet["source"]["reasons"])

    def test_symbol_filtered_list_preserves_source_state_and_source_isolation(self):
        """The runtime facade may page this query without opening unrelated traces."""
        source_a, source_b = "symbol-source-a", "symbol-source-b"
        log_a, log_b = Path(self.directory.name) / "symbol-a.log", Path(self.directory.name) / "symbol-b.log"
        log_a.write_bytes(line(trace="7" * 32, span="8" * 16, method="entry"))
        log_b.write_bytes(line(trace="9" * 32, span="a" * 16, method="entry"))
        self.tool.ingest(self.tenant, source_a, log_a, self.ref, CONFIG)
        self.tool.ingest(self.tenant, source_b, log_b, self.ref, CONFIG)
        symbol = self.index["methods"][0]
        listed = self.tool.query_traces_for_symbol(self.tenant, source_a, self.ref, symbol, limit=1, offset=0)
        self.assertEqual([{"traceId": "7" * 32, "spanRecords": 1}], listed["traces"])
        self.assertEqual("CURRENT", listed["source"]["freshness"])
        self.assertTrue(self.tool.trace_matches_symbol(self.tenant, source_a, self.ref, symbol, "7" * 32))
        self.assertFalse(self.tool.trace_matches_symbol(self.tenant, source_a, self.ref, symbol, "9" * 32))
        self.assertEqual("OBSERVED", self.tool.query_trace(self.tenant, source_a, self.ref, "7" * 32)["status"])
        missing = self.tool.query_traces_for_symbol(self.tenant, "not-ingested", self.ref, symbol)
        self.assertEqual("NOT_INGESTED", missing["source"]["freshness"])

    def test_route_observation_is_direct_scoped_and_replay_sensitive(self):
        route_trace, client_trace, old_trace = "7" * 32, "8" * 32, "9" * 32
        route_span, client_span, old_span = "a" * 16, "b" * 16, "c" * 16
        self.log.write_bytes(
            line(trace=route_trace, span=route_span, kind=2, http_method="POST", http_route="/posts")
            + line(trace=client_trace, span=client_span, kind=3, http_method="POST", http_route="/posts")
            + line(trace=old_trace, span=old_span, method="sharedHandler")
        )
        self.assertEqual(3, self.ingest()["accepted"])
        listed = self.tool.query_traces_for_route(self.tenant, self.source, self.ref, "POST", "/posts")
        self.assertEqual([{"traceId": route_trace, "spanRecords": 1}], listed["traces"])
        self.assertEqual({"httpMethod": "POST", "httpRoute": "/posts"}, listed["selection"])
        self.assertEqual("HTTP_ROUTE_OBSERVED", listed["basis"])
        self.assertTrue(self.tool.trace_matches_route(self.tenant, self.source, self.ref, "POST", "/posts", route_trace))
        self.assertFalse(self.tool.trace_matches_route(self.tenant, self.source, self.ref, "GET", "/posts", route_trace))
        self.assertFalse(self.tool.trace_matches_route(self.tenant, self.source, self.ref, "POST", "/posts", client_trace))
        self.assertFalse(self.tool.trace_matches_route(self.tenant, self.source, self.ref, "POST", "/posts", old_trace))
        detail = self.tool.query_trace(self.tenant, self.source, self.ref, route_trace)
        self.assertEqual(("SERVER", "POST", "/posts"),
                         (detail["spans"][0]["spanKind"], detail["spans"][0]["httpMethod"], detail["spans"][0]["httpRoute"]))
        old_detail = self.tool.query_trace(self.tenant, self.source, self.ref, old_trace)
        self.assertEqual((None, None, None), (old_detail["spans"][0]["spanKind"],
                                               old_detail["spans"][0]["httpMethod"], old_detail["spans"][0]["httpRoute"]))

        with self.log.open("ab") as stream:
            stream.write(line(trace=route_trace, span=route_span, kind=2, http_method="POST", http_route="/posts"))
        self.assertEqual(1, self.ingest()["replayed"])
        with self.log.open("ab") as stream:
            stream.write(line(trace=route_trace, span=route_span, kind=2, http_method="PUT", http_route="/posts"))
        self.assertEqual(1, self.ingest()["conflicts"])

    def test_route_query_rejects_invalid_input_and_identity_mismatch(self):
        self.log.write_bytes(line(kind=2, http_method="POST", http_route="/posts"))
        self.ingest()
        for method, route in (("post", "/posts"), ("POST", "https://host/posts"),
                              ("POST", "/posts?q=private"), ("POST", "/posts\nnext")):
            with self.assertRaises(ValueError):
                self.tool.query_traces_for_route(self.tenant, self.source, self.ref, method, route)
        other_tenant = "trace-other-" + uuid.uuid4().hex
        other_ref = SnapshotRef(other_tenant, self.ref.run_id, self.ref.index_sha256)
        with self.assertRaises(ValueError):
            self.tool.trace_matches_route(other_tenant, self.source, self.ref, "POST", "/posts", TRACE)
        self.assertFalse(self.tool.trace_matches_route(self.tenant, "other-source", self.ref, "POST", "/posts", TRACE))
        other_ref = SnapshotRef(self.tenant, "other-run", "d" * 64)
        self.assertEqual([], self.tool.query_traces_for_route(
            self.tenant, self.source, other_ref, "POST", "/posts")["traces"])
        self.assertFalse(self.tool.trace_matches_route(
            self.tenant, self.source, other_ref, "POST", "/posts", TRACE))


if __name__ == "__main__":
    unittest.main()
