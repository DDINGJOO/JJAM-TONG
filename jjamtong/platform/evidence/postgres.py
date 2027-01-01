"""One local adapter implements two independent ports, with atomic publication."""
from contextlib import contextmanager
import json
from pathlib import Path
import time

import psycopg
from psycopg.types.json import Jsonb

from .contracts import (EvidenceTimeout, GraphResult, SnapshotConflict, SnapshotRef, VersionMismatch,
                        identifier, prepare, symbol_json)
from jjamtong.tools.method_evidence.evidence import validate_index

PREFIX = "jjamtong_evidence_v1."
_SCHEMA = PREFIX.rstrip(".")
_TABLE_COLUMNS = {
    "analysis": "tenant_id:text run_id:text index_sha256:text projection_sha256:text document:jsonb coverage:jsonb",
    "method": "tenant_id:text run_id:text analyzer:text symbol:text",
    "call": "tenant_id:text run_id:text analyzer:text ordinal:integer caller:text target:text evidence:jsonb",
}
_KEYS = {
    "analysis": ["PRIMARY KEY (tenant_id, run_id)"],
    "method": ["PRIMARY KEY (tenant_id, run_id, analyzer, symbol)",
               f"FOREIGN KEY (tenant_id, run_id) REFERENCES {PREFIX}analysis(tenant_id, run_id)"],
    "call": ["PRIMARY KEY (tenant_id, run_id, analyzer, ordinal)",
             f"FOREIGN KEY (tenant_id, run_id, analyzer, caller) REFERENCES {PREFIX}method(tenant_id, run_id, analyzer, symbol)",
             f"FOREIGN KEY (tenant_id, run_id, analyzer, target) REFERENCES {PREFIX}method(tenant_id, run_id, analyzer, symbol)"],
}
_OUTBOUND = f"CREATE INDEX call_outbound ON {PREFIX}call USING btree (tenant_id, run_id, analyzer, caller, target, ordinal)"
_READ_ONLY = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"


class IncompatibleSchema(ValueError):
    """The existing schema needs an explicit migration."""


class PostgresEvidenceStore:
    def __init__(self, dsn):
        self.dsn = dsn

    def _connect(self):
        return psycopg.connect(self.dsn, connect_timeout=3,
                               options="-c statement_timeout=5000 -c lock_timeout=3000")

    def initialize(self):
        with self._connect() as conn:
            # Serialize initializers and deparse catalog definitions consistently.
            conn.execute("SET LOCAL search_path = pg_catalog")
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (_SCHEMA,))
            if conn.execute("SELECT to_regnamespace(%s)", (_SCHEMA,)).fetchone()[0] is None:
                conn.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            self._check_schema(conn)

    @staticmethod
    def _check_schema(conn):
        tables = conn.execute(
            "SELECT relname FROM pg_class WHERE relnamespace=to_regnamespace(%s) "
            "AND relname=ANY(%s) AND relkind='r' AND relpersistence='p' AND NOT relispartition",
            (_SCHEMA, list(_TABLE_COLUMNS)),
        ).fetchall()
        if {name for name, in tables} != _TABLE_COLUMNS.keys():
            raise IncompatibleSchema("Required v1 tables are missing or incompatible")
        conn.execute("LOCK TABLE " + ", ".join("ONLY " + PREFIX + table for table in _TABLE_COLUMNS)
                     + " IN SHARE UPDATE EXCLUSIVE MODE")
        inherited = conn.execute(
            "SELECT 1 FROM pg_inherits i JOIN pg_class c ON c.oid IN (i.inhrelid,i.inhparent) "
            "WHERE c.relnamespace=to_regnamespace(%s) AND c.relname=ANY(%s) LIMIT 1",
            (_SCHEMA, list(_TABLE_COLUMNS)),
        ).fetchone()
        if inherited:
            raise IncompatibleSchema("Required v1 tables cannot use inheritance")
        for table, required in _TABLE_COLUMNS.items():
            columns = conn.execute(
                "SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef, "
                "attcollation=(SELECT typcollation FROM pg_type WHERE oid=atttypid), "
                "attidentity='', attgenerated='' "
                "FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum",
                (PREFIX + table,),
            ).fetchall()
            expected = [(*column.split(":"), True, False, True, True, True) for column in required.split()]
            if columns != expected:
                raise IncompatibleSchema("Required v1 columns are incompatible")
            # Standalone unique indexes have no pg_constraint entry, but can
            # still reject a valid v1 publication. Plain indexes add no such rule.
            unexpected_index = conn.execute(
                "SELECT 1 FROM pg_index i WHERE i.indrelid=%s::regclass "
                "AND (i.indisunique OR i.indisexclusion) AND NOT EXISTS ("
                "SELECT 1 FROM pg_constraint c WHERE c.conrelid=i.indrelid "
                "AND c.conindid=i.indexrelid AND c.contype='p') LIMIT 1",
                (PREFIX + table,),
            ).fetchone()
            if unexpected_index:
                raise IncompatibleSchema("Unexpected unique or exclusion index on a v1 table")
            constraints = conn.execute(
                # PostgreSQL 17 implements each ordinary foreign key with two
                # checks on each side. A validated definition can be disabled.
                "SELECT pg_get_constraintdef(c.oid), c.convalidated AND (c.contype <> 'f' OR ("
                "SELECT count(*)=4 AND bool_and(t.tgenabled IN ('O','A')) "
                "FROM pg_trigger t WHERE t.tgconstraint=c.oid AND t.tgisinternal)) "
                "FROM pg_constraint c "
                "WHERE conrelid=%s::regclass AND contype IN ('p','f','u','x','c')", (PREFIX + table,),
            ).fetchall()
            if sorted(constraints) != sorted((key, True) for key in _KEYS[table]):
                raise IncompatibleSchema("Required v1 constraints are incompatible")
        outbound = conn.execute(
            "SELECT pg_get_indexdef(i.indexrelid), i.indisvalid AND i.indisready AND i.indislive "
            "FROM pg_class c LEFT JOIN pg_index i ON i.indexrelid=c.oid "
            "WHERE c.relnamespace=to_regnamespace(%s) AND c.relname='call_outbound'", (_SCHEMA,),
        ).fetchone()
        if outbound is None:
            conn.execute(_OUTBOUND)
        elif outbound != (_OUTBOUND, True):
            raise IncompatibleSchema("Existing call_outbound index is incompatible")

    def publish(self, tenant, index):
        identifier(tenant)
        # Copy through JSON before validation: caller mutation cannot change the
        # verified document after graph derivation or during publication.
        index = json.loads(json.dumps(index, ensure_ascii=False))
        derived = prepare(index)
        ref = SnapshotRef(tenant, index["analysisRunId"], index["indexSha256"])
        coverage = {name: value["coverage"] for name, value in derived.items()}
        with self._connect() as conn:
            created = conn.execute(
                "INSERT INTO " + PREFIX + "analysis VALUES (%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (tenant_id,run_id) DO NOTHING RETURNING run_id",
                (tenant, ref.run_id, ref.index_sha256, ref.index_sha256, Jsonb(index), Jsonb(coverage))
            ).fetchone()
            if created is None:
                prior = conn.execute("SELECT index_sha256 FROM " + PREFIX +
                                     "analysis WHERE tenant_id=%s AND run_id=%s",
                                     (tenant, ref.run_id)).fetchone()
                if prior is None:
                    raise RuntimeError("Published run disappeared during conflict resolution; retry")
                if prior[0] != ref.index_sha256:
                    raise SnapshotConflict("Run already published with different content")
                return False
            self._insert_projection(conn, ref, derived)
        return True

    def _insert_projection(self, conn, ref, derived):
        for analyzer, rows in derived.items():
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO " + PREFIX + "method VALUES (%s,%s,%s,%s)",
                                [(ref.tenant, ref.run_id, analyzer, node) for node in rows["nodes"]])
                cur.executemany("INSERT INTO " + PREFIX + "call VALUES (%s,%s,%s,%s,%s,%s,%s)",
                                [(ref.tenant, ref.run_id, analyzer, ordinal, caller, target, Jsonb(call))
                                 for ordinal, caller, target, call in rows["edges"]])

    @staticmethod
    def _stamp(row, ref):
        if row[0] != ref.index_sha256 or row[1] != ref.index_sha256:
            raise VersionMismatch("Stored source/projection differs from the requested index")

    def load(self, ref):
        try:
            with self._connect() as conn:
                return self._load(conn, ref)
        except psycopg.errors.QueryCanceled:
            raise EvidenceTimeout("Evidence snapshot query time budget exceeded") from None

    @classmethod
    def _load(cls, conn, ref):
        row = conn.execute("SELECT index_sha256,projection_sha256,document FROM " + PREFIX +
                           "analysis WHERE tenant_id=%s AND run_id=%s",
                           (ref.tenant, ref.run_id)).fetchone()
        if row is None:
            return None
        cls._stamp(row, ref)
        index = validate_index(row[2])
        if index["indexSha256"] != ref.index_sha256 or index["analysisRunId"] != ref.run_id:
            raise VersionMismatch("Stored document differs from requested analysis")
        return index

    @contextmanager
    def graph_snapshot(self, ref):
        """Read the checked index and its projection in one read-only transaction."""
        try:
            with self._connect() as conn:
                conn.execute(_READ_ONLY)
                yield _GraphSnapshot(conn, ref, self._load(conn, ref))
        except psycopg.errors.QueryCanceled:
            raise EvidenceTimeout("Evidence snapshot query time budget exceeded") from None

    def walk(self, request):
        try:
            return self._read_graph(request)
        except psycopg.errors.QueryCanceled:
            # Timeout before traversal/root validation: do not imply missing history.
            return GraphResult(request, "UNRESOLVED", [], [], ["TIME_BUDGET"], {})

    def _read_graph(self, request):
        with self._connect() as conn:
            # One stable view even if another writer publishes unrelated builds.
            conn.execute(_READ_ONLY)
            return self._read_graph_in(conn, request)

    @classmethod
    def _read_graph_in(cls, conn, request):
        ref, analyzer = request.ref, request.analyzer
        row = conn.execute("SELECT index_sha256,projection_sha256,coverage FROM " + PREFIX +
                           "analysis WHERE tenant_id=%s AND run_id=%s",
                           (ref.tenant, ref.run_id)).fetchone()
        if row is None:
            return GraphResult(request, "UNRESOLVED", [], [], ["HISTORY_NOT_COLLECTED"], {})
        cls._stamp(row, ref)
        coverage = row[2][analyzer]
        root = symbol_json(request.root)
        exists = conn.execute("SELECT 1 FROM " + PREFIX + "method WHERE tenant_id=%s "
                              "AND run_id=%s AND analyzer=%s AND symbol=%s",
                              (ref.tenant, ref.run_id, analyzer, root)).fetchone()
        if not exists:
            return GraphResult(request, "UNRESOLVED", [], [], ["ROOT_NOT_IN_ANALYZER"], coverage)
        return cls._walk(conn, request, coverage, root)

    @staticmethod
    def _walk(conn, request, coverage, root):
        visited, frontier, calls, reasons = {root}, [root], [], set()
        ref = request.ref
        deadline = time.monotonic() + 5
        for depth in range(request.max_depth + 1):
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                reasons.add("TIME_BUDGET")
                break
            try:
                conn.execute("SELECT set_config('statement_timeout',%s,true)", (str(remaining_ms) + "ms",))
                if depth == request.max_depth:
                    # The depth limit omits outgoing calls, even to visited methods.
                    beyond = conn.execute(
                        "SELECT 1 FROM " + PREFIX + "call WHERE tenant_id=%s AND run_id=%s "
                        "AND analyzer=%s AND caller=ANY(%s) LIMIT 1",
                        (ref.tenant, ref.run_id, request.analyzer, frontier)).fetchone()
                    if beyond:
                        reasons.add("DEPTH_LIMIT")
                    break
                rows = conn.execute(
                    "SELECT target,evidence FROM " + PREFIX + "call WHERE tenant_id=%s AND run_id=%s "
                    "AND analyzer=%s AND caller=ANY(%s) ORDER BY caller,target,ordinal LIMIT %s",
                    (ref.tenant, ref.run_id, request.analyzer, frontier,
                     request.max_edges - len(calls) + 1)).fetchall()
            except psycopg.errors.QueryCanceled:
                conn.rollback()
                reasons.add("TIME_BUDGET")
                break
            next_frontier = []
            for target, evidence in rows:
                if len(calls) >= request.max_edges:
                    reasons.add("EDGE_LIMIT")
                    break
                if target not in visited:
                    if len(visited) >= request.max_nodes:
                        reasons.add("NODE_LIMIT")
                        break
                    visited.add(target)
                    next_frontier.append(target)
                calls.append(evidence)
            if reasons or not next_frontier:
                break
            frontier = next_frontier
        if time.monotonic() >= deadline:
            reasons.add("TIME_BUDGET")
        for field, reason in (("unresolved", "ANALYZER_UNRESOLVED"),
                              ("excluded", "ANALYZER_EXCLUDED"), ("danglingCalls", "DANGLING_STATIC_CALLS")):
            if coverage[field]:
                reasons.add(reason)
        return GraphResult(request, "PARTIAL" if reasons else "STATIC_CANDIDATES",
                           [json.loads(node) for node in sorted(visited)], calls,
                           sorted(reasons), coverage)


class _GraphSnapshot:
    """Reader ports bound to the single reference and transaction opened by the CLI."""

    def __init__(self, conn, ref, index):
        self.conn, self.ref, self.index = conn, ref, index

    def load(self, ref):
        return self.index if ref == self.ref else None

    def walk(self, request):
        if request.ref != self.ref:
            raise VersionMismatch("Graph requested outside the selected snapshot")
        return PostgresEvidenceStore._read_graph_in(self.conn, request)
