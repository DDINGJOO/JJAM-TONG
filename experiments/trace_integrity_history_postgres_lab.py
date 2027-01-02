#!/usr/bin/env python3
"""Opt-in PostgreSQL comparison for synthetic trace-integrity-v2 report history.

This is a disposable local experiment, not a product storage decision or an
operational history service.  ``--with-postgres`` starts only a labelled,
randomly named local ``postgres:17.11`` container with ``--pull=never`` and
removes only that verified container and its verified named volume afterwards.
``--with-unix-socket`` runs the same checks in a throwaway schema on a freshly
initialized private PostgreSQL 17.11 cluster selected by PGHOST. Use the
synthetic runner login and the postgres database. It starts no Docker objects.
The aggregate JSON contains neither report bytes, paths, credentials, nor a
connection string.

Snapshot assertions cite PostgreSQL's transaction-isolation documentation:
https://www.postgresql.org/docs/current/transaction-iso.html
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import psycopg
    from psycopg import sql
except ImportError as error:  # pragma: no cover - depends on local lab venv
    raise SystemExit("run with .local/storage-lab/venv/bin/python (psycopg is required)") from error

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))

from experiments.trace_integrity_history_lab import (
    DEFAULT_PAGE_SIZE,
    LARGE_COUNT_MAX,
    LARGE_COUNT_MIN,
    PAGE_LIMIT_MAX,
    SCOPE,
    TRACE_ID,
    _IndexedReports,
    _Runtime,
    _actual_list,
    _entries,
    _page_all,
    _write_registry,
)
from jjamtong.tools.service_analysis.trace_integrity import (
    MAX_REPORTS,
    TraceIntegrityWorkspace,
    _report,
)


POSTGRES_IMAGE = "postgres:17.11"
LAB_LABEL = "org.jjamtong.trace-integrity-history-lab"
POSTGRES_ISOLATION_DOC = "https://www.postgresql.org/docs/current/transaction-iso.html"


def _scope_values(scope):
    return (scope["tenant"], scope["sourceId"], scope["snapshot"]["runId"],
            scope["snapshot"]["indexSha256"])


class _PostgresReports:
    """Small experiment-only metadata index with parser-backed ``BYTEA`` rereads."""

    def __init__(self, connect, entries):
        self._connect = connect
        self.status = "AVAILABLE"
        self.table = "trace_integrity_reports_" + secrets.token_hex(8)
        self.connection = connect()
        try:
            with self.connection.transaction():
                with self.connection.cursor() as cursor:
                    cursor.execute(f"CREATE TABLE {self.table} ("
                                   "id text PRIMARY KEY, trace_id text NOT NULL, tenant text NOT NULL, "
                                   "source_id text NOT NULL, run_id text NOT NULL, index_sha256 text NOT NULL, "
                                   "digest text NOT NULL, report_bytes bytea NOT NULL)")
                    cursor.execute(f"CREATE INDEX {self.table}_lookup ON {self.table} "
                                   "(trace_id, tenant, source_id, run_id, index_sha256, id)")
                    for identifier, raw, digest in entries:
                        parsed = _report(raw, digest)
                        original = parsed["provenance"]["original"]
                        snapshot = original["snapshot"]
                        cursor.execute(f"INSERT INTO {self.table} "
                                       "(id, trace_id, tenant, source_id, run_id, index_sha256, digest, report_bytes) "
                                       "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                                       (identifier, parsed["selection"]["traceId"], original["tenant"],
                                        original["sourceId"], snapshot["runId"], snapshot["indexSha256"],
                                        digest, raw))
        except (KeyError, TypeError, ValueError, psycopg.Error):
            self.connection.rollback()
            self.status = "UNAVAILABLE"

    def close(self):
        self.connection.close()

    def _page(self, cursor, trace_id, scope, limit, after):
        if not 1 <= limit <= PAGE_LIMIT_MAX:
            raise ValueError("page limit outside bounded experiment")
        tenant, source_id, run_id, index_sha256 = _scope_values(scope)
        statement = (f"SELECT id FROM {self.table} WHERE trace_id=%s AND tenant=%s AND source_id=%s "
                     "AND run_id=%s AND index_sha256=%s")
        values = [trace_id, tenant, source_id, run_id, index_sha256]
        if after is not None:
            statement += " AND id>%s"
            values.append(after)
        cursor.execute(statement + " ORDER BY id LIMIT %s", values + [limit + 1])
        rows = [row[0] for row in cursor.fetchall()]
        ids = rows[:limit]
        return {"status": "AVAILABLE" if ids else "NOT_FOUND", "ids": ids,
                "next": ids[-1] if len(rows) > limit else None}

    def list(self, trace_id, scope, limit, after=None):
        if self.status != "AVAILABLE":
            return {"status": self.status, "ids": [], "next": None}
        with self.connection.cursor() as cursor:
            return self._page(cursor, trace_id, scope, limit, after)

    def detail(self, identifier, trace_id, scope):
        if self.status != "AVAILABLE":
            return {"status": self.status}
        tenant, source_id, run_id, index_sha256 = _scope_values(scope)
        with self.connection.cursor() as cursor:
            cursor.execute(f"SELECT digest, report_bytes FROM {self.table} WHERE id=%s AND trace_id=%s "
                           "AND tenant=%s AND source_id=%s AND run_id=%s AND index_sha256=%s",
                           (identifier, trace_id, tenant, source_id, run_id, index_sha256))
            row = cursor.fetchone()
        if row is None:
            return {"status": "NOT_FOUND"}
        try:
            parsed = _report(bytes(row[1]), row[0])
            if parsed["selection"]["traceId"] != trace_id:
                raise ValueError("changed report selection")
            return {"status": "AVAILABLE", "id": identifier, "result": parsed["result"]}
        except ValueError:
            return {"status": "UNAVAILABLE"}

    def count(self):
        with self.connection.cursor() as cursor:
            cursor.execute(f"SELECT count(*) FROM {self.table}")
            return cursor.fetchone()[0]

    def snapshot_pages(self, page_size, after_first_page):
        """Use one read-only Repeatable Read transaction, never a product cursor."""
        with self.connection.transaction():
            with self.connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                first = self._page(cursor, TRACE_ID, SCOPE, page_size, None)
                after_first_page()
                second = self._page(cursor, TRACE_ID, SCOPE, page_size, first["next"])
        return first, second


class _LocalPostgres:
    """Owns exactly one labelled local container and volume for one experiment run."""

    def __init__(self):
        self.token = secrets.token_hex(12)
        self.name = "jjamtong-trace-history-" + self.token
        self.volume = self.name + "-data"
        self.password = secrets.token_urlsafe(24)
        self.container_id = None
        self.container_created = False
        self.volume_created = False
        self.port = None

    def _docker(self, *arguments):
        try:
            return subprocess.run(["docker", *arguments], check=True, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except (OSError, subprocess.CalledProcessError):
            # Docker can echo command arguments, including POSTGRES_PASSWORD.  Never
            # propagate its text into the public command-line error.
            raise RuntimeError("Docker command failed during isolated PostgreSQL experiment") from None

    def _docker_result(self, *arguments):
        """Return a Docker result only where a nonzero status proves absence."""
        return subprocess.run(["docker", *arguments], check=False, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _removed(self, kind, identifier):
        result = self._docker_result(kind, "inspect", identifier)
        return result.returncode == 1 and "no such" in result.stderr.lower()

    def start(self):
        labels = ["--label", LAB_LABEL + "=true", "--label", "org.jjamtong.run=" + self.token]
        self._docker("volume", "create", *labels, self.volume)
        self.volume_created = True
        started = self._docker("run", "--detach", "--pull=never", "--name", self.name, *labels,
                               "--mount", "type=volume,src=" + self.volume + ",dst=/var/lib/postgresql/data",
                               "--publish", "127.0.0.1::5432", "--env", "POSTGRES_USER=lab",
                               "--env", "POSTGRES_DB=lab", "--env", "POSTGRES_PASSWORD=" + self.password,
                               POSTGRES_IMAGE)
        self.container_id = started.stdout.strip()
        self.container_created = bool(self.container_id)
        if not self.container_created:
            raise RuntimeError("Docker did not return an isolated PostgreSQL container ID")
        inspected = self._docker("inspect", "--format",
                                 "{{.Id}} {{index .Config.Labels \"" + LAB_LABEL + "\"}} {{index .Config.Labels \"org.jjamtong.run\"}} {{(index .NetworkSettings.Ports \"5432/tcp\" 0).HostPort}}",
                                 self.container_id).stdout.strip().split()
        if len(inspected) != 4 or inspected[0] != self.container_id or inspected[1:3] != ["true", self.token]:
            raise RuntimeError("created Docker object identity could not be verified")
        self.port = int(inspected[3])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with psycopg.connect(host="127.0.0.1", port=self.port, user="lab", password=self.password,
                                     dbname="lab", connect_timeout=1):
                    return
            except psycopg.OperationalError:
                time.sleep(0.25)
        raise RuntimeError("isolated PostgreSQL did not become ready")

    def connect(self):
        return psycopg.connect(host="127.0.0.1", port=self.port, user="lab", password=self.password,
                               dbname="lab", autocommit=True)

    def cleanup(self):
        """Remove only objects created by this run, reporting every failed boundary."""
        failures = []
        if self.container_created:
            try:
                inspect = self._docker("inspect", "--format",
                                       "{{.Id}} {{index .Config.Labels \"" + LAB_LABEL + "\"}} {{index .Config.Labels \"org.jjamtong.run\"}}",
                                       self.container_id).stdout.strip().split()
                if inspect == [self.container_id, "true", self.token]:
                    self._docker("rm", "--force", self.container_id)
                    if not self._removed("container", self.container_id):
                        failures.append("container removal was not verified")
                else:
                    failures.append("container ownership could not be verified")
            except (OSError, RuntimeError, subprocess.CalledProcessError):
                failures.append("container cleanup command failed")
        if self.volume_created:
            try:
                labels = self._docker("volume", "inspect", "--format",
                                      "{{index .Labels \"" + LAB_LABEL + "\"}} {{index .Labels \"org.jjamtong.run\"}}",
                                      self.volume).stdout.strip().split()
                if labels == ["true", self.token]:
                    self._docker("volume", "rm", self.volume)
                    if not self._removed("volume", self.volume):
                        failures.append("volume removal was not verified")
                else:
                    failures.append("volume ownership could not be verified")
            except (OSError, RuntimeError, subprocess.CalledProcessError):
                failures.append("volume cleanup command failed")
        if failures:
            raise RuntimeError("isolated PostgreSQL cleanup failed: " + "; ".join(failures))


class _UnixSocketPostgres:
    """Owns one scratch schema in an explicitly supplied synthetic cluster."""

    def __init__(self):
        host = Path(os.environ.get("PGHOST", ""))
        if (not host.is_absolute() or "," in str(host) or not host.is_dir()
                or stat.S_IMODE(host.stat().st_mode) & 0o077 or os.environ.get("PGHOSTADDR")
                or os.environ.get("PGSERVICE") or os.environ.get("PGUSER") != "runner"
                or os.environ.get("PGDATABASE") != "postgres"):
            raise ValueError("Use a private PGHOST Unix socket with PGUSER=runner and PGDATABASE=postgres")
        if psycopg.__version__ != "3.2.12":
            raise ValueError("Unix socket replay requires Psycopg 3.2.12")
        self.options = {"host": str(host), "hostaddr": "", "user": "runner", "dbname": "postgres",
                        "autocommit": True, "connect_timeout": 3}
        self.namespace = "trace_history_lab_" + secrets.token_hex(12)
        self.created = False

    def start(self):
        with psycopg.connect(**self.options, options="-c search_path=pg_catalog") as conn:
            environment = conn.execute("SELECT current_setting('server_version_num'), inet_server_addr() IS NULL,"
                                       " current_user, current_database()").fetchone()
            if environment != ("170011", True, "runner", "postgres"):
                raise ValueError("Unix socket replay requires isolated PostgreSQL 17.11")
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.namespace)))
            self.created = True

    def connect(self):
        return psycopg.connect(**self.options, options=f"-c search_path={self.namespace},pg_catalog")

    def cleanup(self):
        if self.created:
            with psycopg.connect(**self.options, options="-c search_path=pg_catalog") as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.namespace)))


def _validate_inputs(common_count, large_counts, page_size):
    if not 2 <= common_count <= MAX_REPORTS:
        raise ValueError("common_count must be 2..32 for the two-page snapshot case")
    if not 1 <= page_size <= PAGE_LIMIT_MAX:
        raise ValueError("page_size must be 1..32")
    if (not 1 <= len(large_counts) <= 8 or len(set(large_counts)) != len(large_counts)
            or any(count < LARGE_COUNT_MIN or count > LARGE_COUNT_MAX for count in large_counts)):
        raise ValueError("large counts must be 1..8 distinct values in 33..512")


def run_experiment(common_count=32, large_counts=(128, 512), page_size=DEFAULT_PAGE_SIZE, measure=False,
                   *, unix_socket=False):
    """Run a real local PostgreSQL comparison and return aggregate evidence only."""
    _validate_inputs(common_count, large_counts, page_size)
    local = _UnixSocketPostgres() if unix_socket else _LocalPostgres()
    try:
        local.start()
        with (tempfile.TemporaryDirectory(prefix="jjamtong-trace-history-postgres-") as temporary,
              ExitStack() as connections):
            root = Path(temporary)
            common_entries = _entries(common_count, "common")
            common_ids = [entry[0] for entry in common_entries]
            common_registry = _write_registry(root, "common", common_entries)
            existing = TraceIntegrityWorkspace(_Runtime(), common_registry)
            existing_result = existing.trace_integrity({"trace_id": TRACE_ID})
            existing_common = {"status": existing_result["status"],
                               "ids": [item["id"] for item in existing_result["reports"]]}
            sqlite = _IndexedReports(root / "history.sqlite", common_registry)
            connections.callback(sqlite.close)
            postgres_started = time.perf_counter_ns() if measure else None
            postgres = _PostgresReports(local.connect, common_entries)
            connections.callback(postgres.close)
            postgres_build_ns = time.perf_counter_ns() - postgres_started if measure else None
            try:
                sqlite_common = _page_all(sqlite, common_ids, page_size)
                postgres_common = _page_all(postgres, common_ids, page_size)
                if existing_common != {"status": "AVAILABLE", "ids": common_ids}:
                    raise AssertionError("existing workspace did not return expected common IDs")
                expected_detail = {"status": "AVAILABLE", "id": common_ids[0], "result": "MATCHED_INPUTS"}
                postgres_detail = postgres.detail(common_ids[0], TRACE_ID, SCOPE)
                postgres.close()
                postgres_fresh = _PostgresReports.__new__(_PostgresReports)
                postgres_fresh._connect, postgres_fresh.status, postgres_fresh.connection = local.connect, "AVAILABLE", local.connect()
                connections.callback(postgres_fresh.close)
                postgres_fresh.table = postgres.table
                fresh_detail = postgres_fresh.detail(common_ids[0], TRACE_ID, SCOPE)

                # An aborted duplicate registration must leave no partially added row.
                duplicate_rolled_back = False
                try:
                    with postgres_fresh.connection.transaction():
                        with postgres_fresh.connection.cursor() as cursor:
                            cursor.execute(f"INSERT INTO {postgres_fresh.table} "
                                           f"SELECT %s, trace_id, tenant, source_id, run_id, index_sha256, digest, report_bytes "
                                           f"FROM {postgres_fresh.table} WHERE id=%s", ("rolled-back-staged", common_ids[1]))
                            cursor.execute(f"INSERT INTO {postgres_fresh.table} SELECT * FROM {postgres_fresh.table} WHERE id=%s", (common_ids[0],))
                except psycopg.errors.UniqueViolation:
                    duplicate_rolled_back = postgres_fresh.count() == common_count

                wrong_scopes = {
                    "tenant": {"tenant": "other-tenant", "sourceId": SCOPE["sourceId"], "snapshot": dict(SCOPE["snapshot"])},
                    "source": {"tenant": SCOPE["tenant"], "sourceId": "other-source", "snapshot": dict(SCOPE["snapshot"])},
                    "run": {"tenant": SCOPE["tenant"], "sourceId": SCOPE["sourceId"], "snapshot": {"runId": "other-run", "indexSha256": SCOPE["snapshot"]["indexSha256"]}},
                    "indexSha256": {"tenant": SCOPE["tenant"], "sourceId": SCOPE["sourceId"], "snapshot": {"runId": SCOPE["snapshot"]["runId"], "indexSha256": "f" * 64}},
                }
                scope_isolation = {name: {"existing": _actual_list(common_registry, scope=scope)["status"],
                                          "sqlite": sqlite.list(TRACE_ID, scope, page_size)["status"],
                                          "postgresList": postgres_fresh.list(TRACE_ID, scope, page_size)["status"],
                                          "postgresDetail": postgres_fresh.detail(common_ids[0], TRACE_ID, scope)["status"]}
                                   for name, scope in wrong_scopes.items()}

                large = {}
                for count in large_counts:
                    entries = _entries(count, "large")
                    ids = [entry[0] for entry in entries]
                    registry = _write_registry(root, "large-" + str(count), entries)
                    sqlite_large = _IndexedReports(root / ("large-" + str(count) + ".sqlite"), registry)
                    postgres_large = _PostgresReports(local.connect, entries)
                    try:
                        large[str(count)] = {"registryBytes": registry.stat().st_size,
                                             "existing": {"status": _actual_list(registry)["status"]},
                                             "sqlite": _page_all(sqlite_large, ids, page_size),
                                             "postgres": _page_all(postgres_large, ids, page_size)}
                    finally:
                        sqlite_large.close()
                        postgres_large.close()

                digest_id, digest_raw, _ = _entries(1, "digest")[0]
                digest = _PostgresReports(local.connect, [(digest_id, digest_raw, hashlib.sha256(digest_raw).hexdigest())])
                try:
                    with digest.connection.cursor() as cursor:
                        cursor.execute(f"UPDATE {digest.table} SET report_bytes=report_bytes || %s WHERE id=%s", (b" ", digest_id))
                    digest_reread = digest.detail(digest_id, TRACE_ID, SCOPE)
                finally:
                    digest.close()

                asymmetric = json.loads(digest_raw)
                asymmetric["provenance"]["candidate"]["sourceId"] = "other-source"
                asymmetric_raw = json.dumps(asymmetric).encode("utf-8")
                invalid = _PostgresReports(local.connect, [("asymmetric", asymmetric_raw, hashlib.sha256(asymmetric_raw).hexdigest())])
                try:
                    asymmetric_status = invalid.list(TRACE_ID, SCOPE, page_size)["status"]
                finally:
                    invalid.close()

                # Concurrent committed deletion/addition after page one: the RR read keeps its snapshot;
                # a fresh transaction intentionally sees current committed state instead.
                mutation_id, mutation_raw, mutation_digest = _entries(1, "page-added")[0]
                def mutate_between_pages():
                    with local.connect() as writer:
                        with writer.cursor() as cursor:
                            cursor.execute(f"DELETE FROM {postgres_fresh.table} WHERE id=%s", (common_ids[0],))
                            parsed = _report(mutation_raw, mutation_digest)
                            original = parsed["provenance"]["original"]
                            snapshot = original["snapshot"]
                            cursor.execute(f"INSERT INTO {postgres_fresh.table} VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                                           (mutation_id, TRACE_ID, original["tenant"], original["sourceId"], snapshot["runId"], snapshot["indexSha256"], mutation_digest, mutation_raw))
                snapshot_page_size = min(page_size, common_count - 1)
                first, second = postgres_fresh.snapshot_pages(snapshot_page_size, mutate_between_pages)
                snapshot_ids = first["ids"] + second["ids"]
                fresh_after_mutation = _page_all(postgres_fresh, [*common_ids[1:], mutation_id], page_size)["ids"]
                postgres_fresh.close()
            finally:
                sqlite.close()

    finally:
        local.cleanup()

    checks = {
        "commonExactEquality": sqlite_common["ids"] == postgres_common["ids"] == common_ids,
        "existingCommonExactEquality": existing_common == {"status": "AVAILABLE", "ids": common_ids},
        "detailRereadBeforeMutation": postgres_detail == expected_detail,
        "freshConnectionDetail": fresh_detail == expected_detail,
        "duplicateRegistrationRolledBack": duplicate_rolled_back,
        "scopeHiddenFromListAndDetail": all(value == {"existing": "NOT_FOUND", "sqlite": "NOT_FOUND", "postgresList": "NOT_FOUND", "postgresDetail": "NOT_FOUND"} for value in scope_isolation.values()),
        "largeExistingUnavailable": all(value["existing"]["status"] == "UNAVAILABLE" for value in large.values()),
        "largeExactBoundedIds": all(value["sqlite"]["ids"] == value["postgres"]["ids"] == [f"large-{n:04d}" for n in range(int(count))] and value["postgres"]["pages"] == (int(count) + page_size - 1) // page_size for count, value in large.items()),
        "rereadDigestRejected": digest_reread == {"status": "UNAVAILABLE"},
        "asymmetricProvenanceRejected": asymmetric_status == "UNAVAILABLE",
        "repeatableReadSnapshotStable": snapshot_ids == common_ids[:2 * snapshot_page_size],
        "freshTransactionSeesCommittedChange": fresh_after_mutation == [*common_ids[1:], mutation_id],
    }
    if not all(checks.values()):
        raise AssertionError("PostgreSQL trace-integrity history experiment check failed")
    return {"schema": "jjamtong.trace-integrity-history-postgres-lab.v1", "mode": "EXPERIMENT_ONLY",
            "storage": "isolated-disposable-local-postgres", "automaticAdoption": False,
            "publicOutput": "aggregate-only-no-report-bytes-paths-or-credentials",
            "postgres": {**({"transport": "unix-socket", "version": "17.11"} if unix_socket else {"image": POSTGRES_IMAGE}),
                         "schemaChoice": "metadata columns plus digest-pinned BYTEA reread; composite scope/list index", "isolationReference": POSTGRES_ISOLATION_DOC},
            "workloads": {"common": common_count, "large": list(large_counts), "pageSize": page_size},
            "common": {"existing": existing_common, "sqlite": sqlite_common, "postgres": postgres_common},
            "large": {count: {"registryBytes": value["registryBytes"], "existing": value["existing"], "sqlite": {"count": len(value["sqlite"]["ids"]), "pages": value["sqlite"]["pages"]}, "postgres": {"count": len(value["postgres"]["ids"]), "pages": value["postgres"]["pages"]}} for count, value in large.items()},
            "checks": checks, "measurements": {"enabled": measure, "sampleSize": 1 if measure else 0, "postgresBuildNs": postgres_build_ns},
            "limitations": ["Opt-in local experiment only; it does not select PostgreSQL or create a product cursor contract.", "Repeatable Read is compared only for one read-only two-page transaction; a fresh transaction deliberately observes later committed changes.", "The synthetic v2 parser and digest reread test metadata integrity, not retention, authorization, recovery, or production capacity."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    location = parser.add_mutually_exclusive_group(required=True)
    location.add_argument("--with-postgres", action="store_true", help="run the disposable local Docker experiment")
    location.add_argument("--with-unix-socket", action="store_true", help="use a private synthetic cluster over PGHOST")
    parser.add_argument("--common-count", type=int, default=32)
    parser.add_argument("--large-counts", default="128,512")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument("--measure", action="store_true")
    args = parser.parse_args(argv)
    try:
        large_counts = tuple(int(value) for value in args.large_counts.split(",") if value)
        print(json.dumps(run_experiment(args.common_count, large_counts, args.page_size, args.measure,
                                        unix_socket=args.with_unix_socket), sort_keys=True))
    except psycopg.Error:
        parser.error("PostgreSQL connection, query or cleanup failed during isolated comparison")
    except (ValueError, subprocess.CalledProcessError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
