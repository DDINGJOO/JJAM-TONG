"""Explicit PostgreSQL storage for append-only, digest-pinned comparison history."""
from __future__ import annotations

import hashlib
import hmac
from itertools import islice
import json
import re
from uuid import uuid4

import psycopg
from psycopg import sql

from jjamtong.tools.trace_integrity.compare import _valid_text

from .trace_integrity import (
    MAX_REPORT_BYTES,
    MAX_REPORTS,
    MAX_TOTAL_REPORT_BYTES,
    _comparison_page,
    _history_limit,
    _ID,
    _matches_report,
    _report,
    _scope_key,
    _SHA256,
    _TRACE,
    _UnsupportedReport,
)

_INSERT_COLUMNS = sql.SQL("report_id, trace_id, tenant, source_id, run_id, index_sha256, digest, report_bytes")
_CONNECT_OPTIONS = "-c statement_timeout=5000 -c lock_timeout=3000 -c transaction_timeout=10000"
_CURSOR = re.compile(r"([12])~([1-9][0-9]{0,18})~([^~]{1,128})~([0-9a-f]{64})\Z")
_REVISION = re.compile(r"[1-9][0-9]{0,18}\Z")


def _identifier(name):
    if not isinstance(name, str) or len(name) > 63 or not _ID.fullmatch(name):
        raise ValueError("Invalid trace history database identifier")
    return name


def _source(tenant, source_id):
    if not _valid_text(tenant) or not _valid_text(source_id):
        raise ValueError("Invalid trace history source")
    return tenant, source_id


def _selection(trace_id, scope):
    if not isinstance(trace_id, str) or not _TRACE.fullmatch(trace_id) or trace_id == "0" * 32:
        raise ValueError("Invalid trace history Trace ID")
    return trace_id, *_scope_key(scope)


def _report_id(identifier):
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise ValueError("Invalid trace history report ID")
    return identifier


def provision_history(conn, *, schema, tenant, source_id, reader, registrar):
    """Create a fresh source index under its owner and grant two dedicated roles."""
    tenant, source_id = _source(tenant, source_id)
    namespace = sql.Identifier(_identifier(schema))
    reader_role, registrar_role = (sql.Identifier(_identifier(role)) for role in (reader, registrar))
    state, reports = (sql.Identifier(schema, name) for name in ("history_state", "reports"))
    allocate = sql.Identifier(schema, "allocate_revision")
    with conn.transaction():
        roles = conn.execute(
            "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname IN (%s, %s)"
            " AND rolname <> current_user AND NOT (rolsuper OR rolcreaterole OR rolreplication OR rolbypassrls)",
            (reader, registrar),
        ).fetchall()
        if len(roles) != 2 or conn.execute(
            "SELECT pg_catalog.pg_has_role(%s::name, %s::name, 'MEMBER')"
            " OR pg_catalog.pg_has_role(%s::name, %s::name, 'MEMBER')"
            " OR pg_catalog.pg_has_role(%s::name, current_user, 'MEMBER')"
            " OR pg_catalog.pg_has_role(%s::name, current_user, 'MEMBER')",
            (reader, registrar, registrar, reader, reader, registrar),
        ).fetchone()[0]:
            raise ValueError("Trace history requires two distinct unprivileged roles")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(namespace))
        conn.execute(sql.SQL("CREATE TABLE {} (singleton boolean PRIMARY KEY CHECK (singleton),"
                             " index_id uuid NOT NULL, revision bigint NOT NULL CHECK (revision >= 0))").format(state))
        conn.execute(sql.SQL("INSERT INTO {} VALUES (true, %s, 0)").format(state), (uuid4(),))
        conn.execute(sql.SQL("""
            CREATE TABLE {} (
                report_id text COLLATE "C" PRIMARY KEY CHECK (report_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{{0,127}}$'),
                trace_id text NOT NULL CHECK (trace_id ~ '^[0-9a-f]{{32}}$' AND trace_id <> repeat('0', 32)),
                tenant text NOT NULL CHECK (tenant = {}),
                source_id text NOT NULL CHECK (source_id = {}),
                run_id text NOT NULL CHECK (octet_length(run_id) BETWEEN 1 AND 128),
                index_sha256 text NOT NULL CHECK (index_sha256 ~ '^[0-9a-f]{{64}}$'),
                digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{{64}}$'),
                report_bytes bytea NOT NULL CHECK (octet_length(report_bytes) BETWEEN 1 AND {}),
                revision bigint NOT NULL UNIQUE CHECK (revision > 0)
            )
            """).format(reports, sql.Literal(tenant), sql.Literal(source_id), sql.Literal(MAX_REPORT_BYTES)))
        conn.execute(sql.SQL("CREATE INDEX ON {} (trace_id, tenant, source_id, run_id, index_sha256, report_id)")
                     .format(reports))
        # The row lock serializes revision allocation through commit, including direct INSERTs.
        conn.execute(sql.SQL("""
            CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp AS $$
            BEGIN
                UPDATE {} SET revision = revision + 1 WHERE singleton RETURNING revision INTO NEW.revision;
                RETURN NEW;
            END;
            $$
            """).format(allocate, state))
        conn.execute(sql.SQL("REVOKE ALL ON FUNCTION {}() FROM PUBLIC, {}, {}")
                     .format(allocate, reader_role, registrar_role))
        conn.execute(sql.SQL("CREATE TRIGGER allocate_revision BEFORE INSERT ON {} FOR EACH ROW EXECUTE FUNCTION {}()")
                     .format(reports, allocate))
        conn.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC, {}, {}").format(namespace, reader_role, registrar_role))
        conn.execute(sql.SQL("REVOKE ALL ON TABLE {}, {} FROM PUBLIC, {}, {}")
                     .format(state, reports, reader_role, registrar_role))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}, {}").format(namespace, reader_role, registrar_role))
        conn.execute(sql.SQL("GRANT SELECT ON TABLE {}, {} TO {}").format(state, reports, reader_role))
        conn.execute(sql.SQL("GRANT INSERT ({}) ON {} TO {}").format(_INSERT_COLUMNS, reports, registrar_role))


def revoke_history_access(conn, *, schema, role):
    """Revoke this index's direct privileges while leaving the reports intact."""
    namespace = sql.Identifier(_identifier(schema))
    principal = sql.Identifier(_identifier(role))
    state, reports = (sql.Identifier(schema, name) for name in ("history_state", "reports"))
    with conn.transaction():
        conn.execute(sql.SQL("REVOKE ALL ON TABLE {}, {} FROM {}").format(state, reports, principal))
        conn.execute(sql.SQL("REVOKE INSERT ({}) ON {} FROM {}").format(_INSERT_COLUMNS, reports, principal))
        conn.execute(sql.SQL("REVOKE USAGE ON SCHEMA {} FROM {}").format(namespace, principal))


def _page(status, reports=(), cursor=None):
    return {"status": status, "reports": list(reports), "nextCursor": cursor}


class PostgresTraceHistory:
    """A source-bound index using a dedicated read or registration login."""

    def __init__(self, dsn, *, schema, tenant, source_id, cursor_key=None):
        self._source = _source(tenant, source_id)
        self._schema = _identifier(schema)
        self._state = sql.Identifier(schema, "history_state")
        self._reports = sql.Identifier(schema, "reports")
        self._dsn = dsn
        if cursor_key is not None and (not isinstance(cursor_key, bytes) or len(cursor_key) < 32):
            raise ValueError("Trace history cursor key requires at least 32 bytes")
        self._cursor_key = cursor_key

    def _connect(self):
        return psycopg.connect(self._dsn, connect_timeout=5, options=_CONNECT_OPTIONS)

    def register(self, trace_id, scope, entries):
        """Register a bounded iterable of (report_id, report_bytes, sha256) atomically."""
        selection = _selection(trace_id, scope)
        if selection[1:3] != self._source:
            raise ValueError("Trace history registration scope differs")
        rows, seen, total = [], set(), 0
        for identifier, raw, digest in islice(entries, MAX_REPORTS + 1):
            _report_id(identifier)
            if (len(rows) == MAX_REPORTS or not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_REPORT_BYTES
                    or not isinstance(digest, str) or not _SHA256.fullmatch(digest) or identifier in seen):
                raise ValueError("Invalid trace history batch entry")
            total += len(raw)
            if total > MAX_TOTAL_REPORT_BYTES:
                raise ValueError("Trace history batch byte limit exceeded")
            parsed = _report(raw, digest, diagnostic_scope=scope)
            if not _matches_report(parsed, trace_id, scope, diagnostic_scope=scope):
                raise ValueError("Trace history registration scope differs")
            seen.add(identifier)
            rows.append((identifier, *selection, digest, raw))
        if not rows:
            raise ValueError("Empty trace history batch")
        insert = sql.SQL("INSERT INTO {} ({}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)").format(self._reports, _INSERT_COLUMNS)
        try:
            with self._connect() as conn, conn.cursor() as cursor:
                cursor.executemany(insert, rows)
        except psycopg.Error:
            raise RuntimeError("Trace history registration failed") from None
        return len(rows)

    def _sign(self, body, index_id, selection):
        context = json.dumps((self._schema, str(index_id), selection, body), separators=(",", ":")).encode("ascii")
        return hmac.new(self._cursor_key, context, hashlib.sha256).hexdigest()

    def _position(self, token, index_id, revision, selection):
        if token is None:
            return revision, ""
        match = _CURSOR.fullmatch(token) if isinstance(token, str) and len(token) <= 256 else None
        if not match:
            raise ValueError("Invalid trace history cursor")
        version, watermark, after, signature = match.groups()
        watermark = int(watermark)
        if version == "1":
            _report_id(after)
        else:
            if not _REVISION.fullmatch(after) or int(after) > watermark:
                raise ValueError("Invalid trace history cursor")
            after = int(after)
        body = token.rsplit("~", 1)[0]
        if watermark > revision or not hmac.compare_digest(self._sign(body, index_id, selection), signature):
            raise ValueError("Invalid trace history cursor")
        return watermark, after

    def query(self, trace_id, scope, *, limit=16, cursor=None, report_id=None):
        """Read a bounded page or one report, checking scope and privileges each time."""
        selection = _selection(trace_id, scope)
        if selection[1:3] != self._source:
            return _page("NOT_FOUND")
        _history_limit(limit)
        if report_id is not None:
            _report_id(report_id)
            if cursor is not None:
                raise ValueError("Invalid trace history detail query")
        elif self._cursor_key is None:
            return _page("UNAVAILABLE")
        selected = sql.SQL(" FROM {} WHERE trace_id=%s AND tenant=%s AND source_id=%s"
                           " AND run_id=%s AND index_sha256=%s").format(self._reports)
        select = sql.SQL("SELECT report_id, digest, report_bytes, revision") + selected
        cursor_context = None
        try:
            with self._connect() as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                if report_id is not None:
                    rows = conn.execute(select + sql.SQL(" AND report_id=%s"), (*selection, report_id)).fetchall()
                else:
                    state = conn.execute(sql.SQL("SELECT index_id, revision FROM {} WHERE singleton")
                                         .format(self._state)).fetchone()
                    if state is None:
                        return _page("UNAVAILABLE")
                    index_id, revision = state
                    watermark, after = self._position(cursor, index_id, revision, selection)
                    if isinstance(after, int):
                        position = conn.execute(sql.SQL("SELECT report_id") + selected + sql.SQL(" AND revision=%s"),
                                                (*selection, after)).fetchone()
                        if position is None:
                            raise ValueError("Invalid trace history cursor")
                        after = position[0]
                    rows = conn.execute(select + sql.SQL(" AND revision<=%s AND report_id>%s ORDER BY report_id LIMIT %s"),
                                        (*selection, watermark, after, limit + 1)).fetchall()
                    if len(rows) > limit:
                        cursor_context = index_id, watermark
                    rows = rows[:limit]
        except psycopg.Error:
            return _page("UNAVAILABLE")
        matches, unsupported = [], False
        try:
            for identifier, digest, raw, _ in rows:
                # SQL already matched the registration scope. It controls access
                # to diagnostics and does not attest to the capture descriptors.
                try:
                    parsed = _report(raw, digest, diagnostic_scope=scope)
                except _UnsupportedReport:
                    unsupported = True
                    continue
                if not _matches_report(parsed, trace_id, scope, diagnostic_scope=scope):
                    raise ValueError("Trace history report scope differs")
                matches.append({"id": identifier, "sha256": digest, **parsed})
        except ValueError:
            return _page("UNAVAILABLE")
        next_cursor = None
        if cursor_context is not None:
            index_id, watermark = cursor_context
            identifier, _, _, revision = rows[-1]
            # A revision can locate a skipped row without exposing its ID in the token.
            body = f"2~{watermark}~{revision}" if unsupported else f"1~{watermark}~{identifier}"
            next_cursor = f"{body}~{self._sign(body, index_id, selection)}"
        return _comparison_page(matches, next_cursor, unsupported=unsupported)
