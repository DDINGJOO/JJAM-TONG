"""Opt-in read failover for two immutable, equivalently authorized local stores."""
from hashlib import sha256
from threading import Lock

import psycopg

from jjamtong.platform.evidence.contracts import GraphResult, VersionMismatch, identifier
from jjamtong.platform.evidence.postgres import PREFIX
from .service import PostgresCatalog

_ACCESS_ERRORS = (psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidAuthorizationSpecification,
                  psycopg.errors.InvalidPassword)


def _connection_lost(error, store):
    if error.sqlstate:
        return error.sqlstate in {"08001", "08003", "08006", "57P01", "57P02", "57P03"}
    # libpq can omit SQLSTATE both for unreachable servers and for rejected
    # logins. Only a non-responding endpoint qualifies for a second read.
    if type(error) is not psycopg.OperationalError or error.pgconn is None:
        return False
    dsn = psycopg.conninfo.make_conninfo(store.dsn, connect_timeout=2)
    return psycopg.pq.PGconn.ping(dsn.encode()) == psycopg.pq.Ping.NO_RESPONSE


def _catalog(store, tenant):
    page = PostgresCatalog(store).snapshots(tenant, 100, 0)
    if not page["snapshots"] or page["hasMore"]:
        raise VersionMismatch("Failover requires a complete catalog of 1 to 100 runs")
    return page["snapshots"]


def _fingerprint(store, tenant):
    # The stored projection stamp alone cannot detect a partially restored
    # method or call table. Stream fixed-size row digests in primary-key order.
    tables = (("analysis", "run_id"), ("method", "run_id,analyzer,symbol"),
              ("call", "run_id,analyzer,ordinal"))
    result = []
    with store._connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for table, order in tables:
            digest = sha256()
            with conn.cursor(name="evidence_rows") as cursor:
                cursor.execute("SELECT sha256(convert_to(to_jsonb(r)::text, 'UTF8')) FROM "
                               + PREFIX + table + " r WHERE tenant_id=%s ORDER BY " + order, (tenant,))
                for row_hash, in cursor:
                    digest.update(row_hash)
            result.append(digest.digest())
    return tuple(result)


class FailoverReader:
    """Pin a trusted, offline primary. Switching back requires a new reader.

    Both databases must remain immutable and offer equivalent permissions
    throughout the reader's lifetime. No replication or write routing is done.
    """

    def __init__(self, primary, standby, tenant):
        self._tenant = identifier(tenant)
        self._primary, self._standby = primary, standby
        self._lock = Lock()
        self._source = "primary"
        self._snapshots = _catalog(primary, tenant)
        self._hashes = {item["ref"]["run_id"]: item["ref"]["index_sha256"]
                        for item in self._snapshots}
        self._fingerprint = _fingerprint(primary, tenant)

    @property
    def source(self):
        with self._lock:
            return self._source

    def _require_active(self):
        if self._source == "denied":
            raise psycopg.errors.InsufficientPrivilege("Access was denied; initialize a new reader")
        if self._source == "disarmed":
            raise VersionMismatch("Evidence changed; initialize a new reader")
        return self._source

    def _read(self, operation):
        with self._lock:
            current = self._require_active()
        try:
            if current == "standby":
                return operation(self._standby)
            return operation(self._primary)
        except _ACCESS_ERRORS:
            # Recovering from a later network outage must not undo a known denial.
            with self._lock:
                self._source = "denied"
            raise
        except VersionMismatch:
            with self._lock:
                self._source = "disarmed"
            raise
        except psycopg.OperationalError as error:
            if current != "primary" or not _connection_lost(error, self._primary):
                raise
        with self._lock:
            if self._require_active() == "primary":
                try:
                    if (_catalog(self._standby, self._tenant) != self._snapshots
                            or _fingerprint(self._standby, self._tenant) != self._fingerprint):
                        raise VersionMismatch("Restored evidence differs from the pinned primary")
                    result = operation(self._standby)
                except _ACCESS_ERRORS:
                    self._source = "denied"
                    raise
                self._source = "standby"
                return result
        return self._read(operation)

    def snapshots(self, tenant, limit, offset):
        if tenant != self._tenant:
            raise ValueError("Reader belongs to another tenant")

        def page(store):
            current = _catalog(store, tenant)
            if current != self._snapshots:
                raise VersionMismatch("Catalog changed since failover setup")
            return {"snapshots": current[offset:offset + limit], "hasMore": len(current) > offset + limit,
                    "limit": limit, "offset": offset, "order": "run-id-desc"}

        return self._read(page)

    def _pinned(self, ref):
        if ref.tenant != self._tenant:
            raise ValueError("Reader belongs to another tenant")
        with self._lock:
            self._require_active()
        if ref.run_id not in self._hashes:
            return False
        if self._hashes[ref.run_id] != ref.index_sha256:
            raise VersionMismatch("Requested hash differs from the pinned run")
        return True

    def load(self, ref):
        if not self._pinned(ref):
            return None

        def read(store):
            index = store.load(ref)
            if index is None:
                raise VersionMismatch("A pinned run disappeared")
            return index

        return self._read(read)

    def walk(self, request):
        if not self._pinned(request.ref):
            return GraphResult(request, "UNRESOLVED", [], [], ["HISTORY_NOT_COLLECTED"], {})

        def read(store):
            result = store.walk(request)
            if "HISTORY_NOT_COLLECTED" in result.reasons:
                raise VersionMismatch("A pinned graph disappeared")
            return result

        return self._read(read)
