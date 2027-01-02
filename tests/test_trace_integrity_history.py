"""Run with python3 -B -m unittest discover -s tests -p 'test_trace_integrity_history*.py' -v.

For real PostgreSQL, set JJAMTONG_TEST_TRACE_HISTORY=1, PGHOST to the private
socket directory of a new 17.11 cluster, PGUSER=runner and PGDATABASE=postgres.
The runner role creates throwaway schemas and unprivileged LOGIN roles.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
from secrets import token_hex
import stat
from tempfile import TemporaryDirectory
import unittest

from experiments.trace_integrity_history_lab import SCOPE, TRACE_ID, _entries
from jjamtong.tools.service_analysis.trace_integrity import MAX_REPORT_BYTES, MAX_REPORTS, TraceIntegrityWorkspace
from jjamtong.tools.trace_integrity.compare import compare


OPT_IN = os.getenv("JJAMTONG_TEST_TRACE_HISTORY") == "1"
if OPT_IN:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from jjamtong.tools.service_analysis.trace_integrity_history import (
        PostgresTraceHistory,
        provision_history,
        revoke_history_access,
    )


def _entry(report_id, report):
    raw = json.dumps(report).encode()
    return report_id, raw, hashlib.sha256(raw).hexdigest()


def _report():
    return json.loads(_entries(1, "fixture")[0][1])


def _unknown_window(root, scope=SCOPE, trace_id=TRACE_ID, *, side="candidate", boundary="both"):
    paths = root / "archive" / "initial.jsonl", root / "second.jsonl"
    paths[0].parent.mkdir(exist_ok=True)
    for path in paths:
        path.write_bytes(b'{"sensitive":"fixture-only-capture"}\n')
    descriptors = {
        name: {**scope, "generation": name, "authority": "synthetic-operator",
               "window": {"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T01:00:00Z"}}
        for name in ("original", "candidate")
    }
    for key in ("from", "to") if boundary == "both" else (boundary,):
        descriptors[side]["window"][key] = None
    return compare(*paths, descriptors["original"], descriptors["candidate"], trace_id=trace_id)


def _registry(root, entries, *, diagnostic_scopes=None):
    registry = root / "registry.json"
    items = []
    for identifier, raw, digest in entries:
        path = root / "immutable" / identifier / "report.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        item = {"id": identifier, "path": str(path.relative_to(root)), "sha256": digest}
        if diagnostic_scopes is not None and identifier in diagnostic_scopes:
            item["diagnosticScope"] = diagnostic_scopes[identifier]
        items.append(item)
    registry.write_text(json.dumps({"schema": "jjamtong.trace-integrity-registry.v1", "reports": items}))
    return registry


class _Runtime:
    def __init__(self, scope=SCOPE, availability="LINKED"):
        self.scope = scope
        self.availability = availability

    def runtime_trace_bounded(self, params, *, max_spans):
        self.last_call = params, max_spans
        return {
            "availability": self.availability,
            "ref": dict(self.scope["snapshot"]),
            "runtimeScope": {"tenant": self.scope["tenant"], "sourceId": self.scope["sourceId"]},
            "trace": {"historicalIntegrity": "UNVERIFIED"},
        }


class _History:
    def __init__(self):
        self.calls = []

    def query(self, trace_id, scope, **options):
        self.calls.append((trace_id, scope, options))
        return {"status": "NOT_FOUND", "reports": [], "nextCursor": None}


class TraceIntegrityHistoryWorkspaceTests(unittest.TestCase):
    def test_file_preserves_pre_read_reason_only_in_explicit_runtime_scope(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            peer = {"tenant": "mint.example", "sourceId": "settlement",
                    "snapshot": {"runId": "job-q", "indexSha256": "2" * 64}}
            entries = [_entry("pending", _unknown_window(root)),
                       _entry("delayed", _unknown_window(root, peer, side="original", boundary="from"))]
            registry = _registry(root, entries, diagnostic_scopes={"pending": SCOPE, "delayed": peer})
            for scope, entry in zip((SCOPE, peer), entries):
                with self.subTest(scope=scope["tenant"]):
                    workspace = TraceIntegrityWorkspace(_Runtime(scope), registry)
                    result = workspace.trace_integrity({"trace_id": TRACE_ID})
                    self.assertEqual(("UNAVAILABLE", [], "UNVERIFIED"),
                                     (result["status"], result["reports"], result["policy"]["historicalIntegrity"]))
                    self.assertEqual([{
                        "id": entry[0], "sha256": entry[2], "comparisonVersion": "trace-integrity-v2",
                        "selection": {"kind": "TRACE_ID", "traceId": TRACE_ID},
                        "result": "INVALID_COMPARISON", "reasons": ["INVALID_DESCRIPTOR_VALUE"],
                        "provenanceStatus": "UNVERIFIED", "scopeBinding": "OPERATOR_DECLARED",
                    }], result["comparisonDiagnostics"])
            changed = {**SCOPE, "snapshot": {**SCOPE["snapshot"], "runId": "other-run"}}
            cases = ((SCOPE, "e" * 32, "LINKED"), (changed, TRACE_ID, "LINKED"),
                     ({**SCOPE, "sourceId": "absent"}, TRACE_ID, "LINKED"),
                     ({**SCOPE, "tenant": "absent"}, TRACE_ID, "LINKED"), (SCOPE, TRACE_ID, "UNAVAILABLE"))
            for scope, trace_id, availability in cases:
                result = TraceIntegrityWorkspace(_Runtime(scope, availability), registry).trace_integrity({"trace_id": trace_id})
                self.assertEqual("NOT_FOUND" if availability == "LINKED" else "UNRESOLVED", result["status"])
                self.assertNotIn("comparisonDiagnostics", result)

    def test_file_rejects_unbound_or_forged_diagnostics(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            diagnostic = _unknown_window(root)
            correct = {"pending": SCOPE}
            foreign = _report()
            foreign["provenance"]["candidate"]["sourceId"] = "foreign"
            cases = ((diagnostic, None), (diagnostic, {"pending": {"tenant": "tenant-only"}}),
                     ({**diagnostic, "result": "MATCHED_INPUTS"}, correct),
                     ({**diagnostic, "provenance": foreign["provenance"]}, correct),
                     ({**diagnostic, "reasons": ["private/path"]}, correct), (foreign, correct))
            for report, bindings in cases:
                with self.subTest(report=report["result"], scope=bindings):
                    registry = _registry(root, [_entry("pending", report)], diagnostic_scopes=bindings)
                    result = TraceIntegrityWorkspace(_Runtime(), registry).trace_integrity({"trace_id": TRACE_ID})
                    self.assertEqual(("UNAVAILABLE", []), (result["status"], result["reports"]))
                    self.assertNotIn("comparisonDiagnostics", result)

    def test_injection_uses_only_verified_selection_and_separates_history_options(self):
        runtime = _Runtime()
        history, peer = _History(), _History()
        workspace = TraceIntegrityWorkspace(runtime, history={
            (SCOPE["tenant"], SCOPE["sourceId"]): history,
            (SCOPE["tenant"], "packaging"): peer,
        })
        params = {"method_id": "method", "trace_id": TRACE_ID, "workspace_generation": "fixed"}
        result = workspace.trace_integrity({**params, "limit": "17", "cursor": "valid-token"})
        self.assertEqual((params, 1), runtime.last_call)
        self.assertEqual([(TRACE_ID, SCOPE, {"limit": 17, "cursor": "valid-token"})], history.calls)
        self.assertEqual(("NOT_FOUND", "UNVERIFIED"), (result["status"], result["policy"]["historicalIntegrity"]))
        runtime.scope = {**SCOPE, "sourceId": "packaging"}
        workspace.trace_integrity({**params, "report_id": "renamed"})
        self.assertEqual([(TRACE_ID, runtime.scope, {"report_id": "renamed"})], peer.calls)
        runtime.scope = {**SCOPE, "tenant": "outside"}
        self.assertEqual("NOT_CONFIGURED", workspace.trace_integrity(params)["status"])
        runtime.scope = SCOPE
        runtime.availability = "UNAVAILABLE"
        self.assertEqual("UNRESOLVED", workspace.trace_integrity(params)["status"])
        self.assertEqual(1, len(history.calls))

    def test_file_default_and_history_query_fields_fail_closed(self):
        params = {"trace_id": TRACE_ID}
        default = TraceIntegrityWorkspace(_Runtime())
        self.assertEqual("NOT_CONFIGURED", default.trace_integrity(params)["status"])
        self.assertNotIn("nextCursor", default.trace_integrity(params))
        with self.assertRaises(ValueError):
            default.trace_integrity({**params, "limit": 1})
        with self.assertRaises(ValueError):
            TraceIntegrityWorkspace(_Runtime(), "unused-registry.json", history={})
        workspace = TraceIntegrityWorkspace(_Runtime(), history={})
        for options in ({"path": "/tmp/report"}, {"tenant": "override"}, {"limit": True}, {"limit": "33"},
                        {"cursor": ""}, {"report_id": "../report"}, {"report_id": "report", "limit": 1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                workspace.trace_integrity({**params, **options})


class _SyntheticPostgresHistory:
    @classmethod
    def setUpClass(cls):
        if psycopg.__version__ != "3.2.12":
            raise RuntimeError("Trace history tests require the repository's Psycopg 3.2.12 pin")
        host = Path(os.environ["PGHOST"])
        if (not host.is_absolute() or "," in str(host) or not host.is_dir()
                or stat.S_IMODE(host.stat().st_mode) & 0o077 or os.environ.get("PGHOSTADDR")
                or os.environ.get("PGSERVICE")):
            raise RuntimeError("PGHOST must be a private Unix socket directory")
        if os.environ.get("PGUSER") != "runner" or os.environ.get("PGDATABASE") != "postgres":
            raise RuntimeError("Trace history tests require PGUSER=runner and PGDATABASE=postgres")
        cls.dsn = make_conninfo(host=str(host), hostaddr="", dbname="postgres", user="runner",
                                connect_timeout=3)
        with psycopg.connect(cls.dsn) as conn:
            environment = conn.execute("SELECT current_setting('server_version_num'), inet_server_addr() IS NULL,"
                                       " current_user, current_database()").fetchone()
            if environment != ("170011", True, "runner", "postgres"):
                raise RuntimeError("Trace history tests require isolated PostgreSQL 17.11 over a Unix socket")

    def setUp(self):
        self.key = b"test-only-hmac-key" * 2
        self.scope = copy.deepcopy(SCOPE)
        self.schema, self.read_role, self.write_role, self.reader, self.writer = self._index(self.scope)

    def _index(self, scope):
        suffix = token_hex(6)
        schema, reader, writer = ("history-" + suffix, "reader-" + suffix, "registrar-" + suffix)
        with psycopg.connect(self.dsn) as conn:
            for role in (reader, writer):
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
            provision_history(conn, schema=schema, tenant=scope["tenant"], source_id=scope["sourceId"],
                              reader=reader, registrar=writer)
        self.addCleanup(self._clean, schema, reader, writer)
        return schema, reader, writer, self._client(schema, scope, reader), self._client(schema, scope, writer)

    def _client(self, schema, scope, role):
        return PostgresTraceHistory(make_conninfo(self.dsn, user=role), schema=schema, tenant=scope["tenant"],
                                    source_id=scope["sourceId"], cursor_key=self.key)

    def _clean(self, schema, reader, writer):
        with psycopg.connect(self.dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
            for role in (reader, writer):
                conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@unittest.skipUnless(OPT_IN, "requires JJAMTONG_TEST_TRACE_HISTORY=1 and an isolated PostgreSQL 17.11")
class PostgresTraceHistoryTests(_SyntheticPostgresHistory, unittest.TestCase):
    def _ids(self, cursor=None, reader=None, scope=None, limit=16):
        reader, scope = reader or self.reader, scope or self.scope
        ids = []
        while True:
            page = reader.query(TRACE_ID, scope, limit=limit, cursor=cursor)
            self.assertEqual("AVAILABLE", page["status"])
            self.assertLessEqual(len(page["reports"]), limit)
            ids.extend(report["id"] for report in page["reports"])
            cursor = page["nextCursor"]
            if cursor is None:
                return ids
            self.assertLess(len(ids), 513)

    def test_replays_32_128_and_512_ids_in_bounded_batches_and_pages(self):
        entries = _entries(512, "case")
        for offset in range(0, 512, MAX_REPORTS):
            batch = entries[offset:offset + MAX_REPORTS]
            self.assertEqual(len(batch), self.writer.register(TRACE_ID, self.scope, iter(batch)))
            if offset + MAX_REPORTS in (32, 128, 512):
                self.assertEqual([entry[0] for entry in entries[:offset + MAX_REPORTS]], self._ids())
        self.assertEqual([entry[0] for entry in entries], self._ids(limit=1))

    def test_batch_validation_duplicate_rollback_and_uncertain_provenance(self):
        report = _report()
        report["result"], report["reasons"] = "PARTIAL_INPUTS", ["LINE_BYTE_LIMIT"]
        report["inputs"]["candidate"]["contentComplete"] = False
        original = _entry("existing", report)
        self.assertEqual(1, self.writer.register(TRACE_ID, self.scope, [original]))
        valid = _entry("staged", report)
        asymmetric = copy.deepcopy(report)
        asymmetric["provenance"]["candidate"]["snapshot"]["runId"] = "different"
        incompatible = copy.deepcopy(report)
        incompatible["version"] = "trace-integrity-v1"
        unknown_period = copy.deepcopy(report)
        unknown_period["provenance"]["candidate"]["window"] = {"from": None, "to": None}
        over_budget = copy.deepcopy(report)
        over_budget["limits"]["timeoutSeconds"] = 10 ** 400
        wrong_source = {**self.scope, "sourceId": "foreign"}
        invalid_batches = ([], [valid, _entry("wrong-snapshot", asymmetric)],
                           [valid, _entry("unsupported", incompatible)], [valid, _entry("unknown-period", unknown_period)],
                           [valid, _entry("over-budget", over_budget)], [valid, valid],
                           [valid, ("bad-sha", original[1], "0" * 64)],
                           [("too-large", b"X" * (MAX_REPORT_BYTES + 1), "0" * 64)],
                           _entries(MAX_REPORTS + 1, "overflow"))
        for batch in invalid_batches:
            with self.subTest(size=len(batch)), self.assertRaises(ValueError):
                self.writer.register(TRACE_ID, self.scope, batch)
        with self.assertRaises(ValueError):
            self.writer.register(TRACE_ID, wrong_source, [valid])
        with self.assertRaisesRegex(RuntimeError, "^Trace history registration failed$"):
            self.writer.register(TRACE_ID, self.scope, [valid, original])
        self.assertEqual(["existing"], self._ids())
        workspace = TraceIntegrityWorkspace(_Runtime(), history={
            (self.scope["tenant"], self.scope["sourceId"]): self.reader,
        })
        result = workspace.trace_integrity({"trace_id": TRACE_ID, "report_id": "existing"})
        saved = result["reports"][0]
        self.assertEqual(("AVAILABLE", "PARTIAL_INPUTS", ["LINE_BYTE_LIMIT"]),
                         (result["status"], saved["result"], saved["reasons"]))
        self.assertNotEqual(saved["provenance"]["original"]["generation"], saved["provenance"]["candidate"]["generation"])
        self.assertEqual("trace-integrity-v2", saved["comparisonVersion"])
        self.assertEqual(original[2], saved["sha256"])
        self.assertEqual(("UNVERIFIED", "NOT_INDEPENDENTLY_AUTHENTICATED", False),
                         (result["policy"]["historicalIntegrity"], result["policy"]["sourceAuthentication"],
                          result["policy"]["automaticAdoption"]))
        self.assertNotIn("report_bytes", saved)
        self.assertNotIn("path", saved)
        unavailable = copy.deepcopy(report)
        unavailable["result"] = "UNAVAILABLE_INPUTS"
        unavailable["reasons"] = ["UNAVAILABLE_INPUT", "EMPTY_INPUT"]
        unavailable["selectedSpanCounts"] = {"original": 0, "candidate": 0}
        unavailable["inputs"]["candidate"]["observedBytes"] = 0
        self.writer.register(TRACE_ID, self.scope, [_entry("missing-capture", unavailable)])
        saved = workspace.trace_integrity({"trace_id": TRACE_ID, "report_id": "missing-capture"})["reports"][0]
        self.assertEqual(("UNAVAILABLE_INPUTS", ["UNAVAILABLE_INPUT", "EMPTY_INPUT"]),
                         (saved["result"], saved["reasons"]))

    def test_comparator_diagnostic_is_bound_and_keeps_the_pagination_budget(self):
        with TemporaryDirectory() as directory:
            report = _unknown_window(Path(directory))
        failed = _entry("a-incomplete", report)
        valid = _entry("b-compared", _report())
        with self.assertRaises(ValueError):
            self.writer.register("e" * 32, self.scope, [failed])
        self.assertEqual(2, self.writer.register(TRACE_ID, self.scope, [failed, valid]))
        first = self.reader.query(TRACE_ID, self.scope, limit=1)
        self.assertEqual(("UNAVAILABLE", []), (first["status"], first["reports"]))
        self.assertTrue(first["nextCursor"])
        self.assertEqual(first["comparisonDiagnostics"],
                         self.reader.query(TRACE_ID, self.scope, report_id=failed[0])["comparisonDiagnostics"])
        self.assertEqual(["INVALID_DESCRIPTOR_VALUE"], first["comparisonDiagnostics"][0]["reasons"])
        second = self.reader.query(TRACE_ID, self.scope, cursor=first["nextCursor"], limit=1)
        self.assertEqual([valid[0]], [item["id"] for item in second["reports"]])
        other = {**self.scope, "snapshot": {**self.scope["snapshot"], "runId": "other-run"}}
        self.assertEqual("NOT_FOUND", self.reader.query(TRACE_ID, other, report_id=failed[0])["status"])

    def test_snapshot_survives_uncommitted_and_new_writes_and_new_reader_instances(self):
        entries = [_entry(name, _report()) for name in ("A", "m", "z")]
        self.writer.register(TRACE_ID, self.scope, entries)
        relation = sql.Identifier(self.schema, "reports")
        pending = _entry("t", _report())
        with psycopg.connect(make_conninfo(self.dsn, user=self.write_role)) as conn:
            conn.execute(sql.SQL("INSERT INTO {} (report_id,trace_id,tenant,source_id,run_id,index_sha256,"
                                 " digest,report_bytes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)").format(relation),
                         (pending[0], TRACE_ID, self.scope["tenant"], self.scope["sourceId"],
                          self.scope["snapshot"]["runId"], self.scope["snapshot"]["indexSha256"], pending[2], pending[1]))
            first = self.reader.query(TRACE_ID, self.scope, limit=1)
            self.assertEqual(["A"], [report["id"] for report in first["reports"]])
        self.writer.register(TRACE_ID, self.scope, [_entry("0", _report()), _entry("n", _report())])
        reopened = self._client(self.schema, self.scope, self.read_role)
        self.assertEqual(["m", "z"], self._ids(first["nextCursor"], reopened, limit=2))
        self.assertEqual(["0", "A", "m", "n", "t", "z"], self._ids(reader=reopened))
        token = first["nextCursor"]
        with self.assertRaises(ValueError):
            reopened.query(TRACE_ID, self.scope, cursor=token.replace("~A~", "~m~"))
        with self.assertRaises(ValueError):
            reopened.query("d" * 32, self.scope, cursor=token)
        changed = {**self.scope, "snapshot": {**self.scope["snapshot"], "runId": "new-run"}}
        with self.assertRaises(ValueError):
            reopened.query(TRACE_ID, changed, cursor=token)

    def test_tenant_source_and_snapshot_isolation_and_immediate_revocation(self):
        report = _report()
        self.writer.register(TRACE_ID, self.scope, [_entry("first", report), _entry("second", report)])
        page = self.reader.query(TRACE_ID, self.scope, limit=1)
        for other in ({**self.scope, "sourceId": "packaging"}, {**self.scope, "tenant": "independent.org"}):
            peer_schema, _, _, peer_reader, peer_writer = self._index(other)
            alternate = copy.deepcopy(report)
            for provenance in alternate["provenance"].values():
                provenance.update(other)
            peer_writer.register(TRACE_ID, other, [_entry("first", alternate)])
            self.assertEqual("NOT_FOUND", self.reader.query(TRACE_ID, other)["status"])
            self.assertEqual("NOT_FOUND", self.reader.query(TRACE_ID, other, report_id="first")["status"])
            self.assertEqual("AVAILABLE", peer_reader.query(TRACE_ID, other)["status"])
            with self.assertRaises(ValueError):
                peer_reader.query(TRACE_ID, other, cursor=page["nextCursor"])
            foreign = self._client(peer_schema, other, self.read_role)
            self.assertEqual("UNAVAILABLE", foreign.query(TRACE_ID, other)["status"])
        for alternate in ({"runId": "different"}, {"indexSha256": "f" * 64}):
            other = {**self.scope, "snapshot": {**self.scope["snapshot"], **alternate}}
            self.assertEqual("NOT_FOUND", self.reader.query(TRACE_ID, other)["status"])
            self.assertEqual("NOT_FOUND", self.reader.query(TRACE_ID, other, report_id="first")["status"])
        self.assertEqual("UNAVAILABLE", self.writer.query(TRACE_ID, self.scope)["status"])
        with self.assertRaises(RuntimeError):
            self.reader.register(TRACE_ID, self.scope, [_entry("reader-insert", report)])
        relation = sql.Identifier(self.schema, "reports")
        for role in (self.read_role, self.write_role):
            for statement in ("DELETE FROM {}", "UPDATE {} SET report_bytes = ''", "TRUNCATE {}"):
                with (self.subTest(role=role, statement=statement),
                      psycopg.connect(make_conninfo(self.dsn, user=role)) as conn,
                      self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction()):
                    conn.execute(sql.SQL(statement).format(relation))
        with psycopg.connect(self.dsn) as conn:
            revoke_history_access(conn, schema=self.schema, role=self.read_role)
            revoke_history_access(conn, schema=self.schema, role=self.write_role)
        self.assertEqual("UNAVAILABLE", self.reader.query(TRACE_ID, self.scope, cursor=page["nextCursor"])["status"])
        self.assertEqual("UNAVAILABLE", self.reader.query(TRACE_ID, self.scope, report_id="first")["status"])
        with self.assertRaises(RuntimeError):
            self.writer.register(TRACE_ID, self.scope, [_entry("revoked", report)])
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(2, conn.execute(sql.SQL("SELECT count(*) FROM {}").format(relation)).fetchone()[0])

    def test_digest_reread_rejects_corruption_in_list_and_detail(self):
        self.writer.register(TRACE_ID, self.scope, _entries(2, "record"))
        relation = sql.Identifier(self.schema, "reports")
        with psycopg.connect(self.dsn) as conn:
            conn.execute(sql.SQL("UPDATE {} SET report_bytes=report_bytes || %s WHERE report_id=%s").format(relation),
                         (b" ", "record-0001"))
        expected = {"status": "UNAVAILABLE", "reports": [], "nextCursor": None}
        self.assertEqual(expected, self.reader.query(TRACE_ID, self.scope, limit=2))
        self.assertEqual(expected, self.reader.query(TRACE_ID, self.scope, report_id="record-0001"))


if __name__ == "__main__":
    unittest.main()
