"""Check scoped reads across a database-only archive in two disposable labs."""
import json
from pathlib import Path
from subprocess import CalledProcessError
import sys
from uuid import uuid4

from psycopg import sql
from psycopg.conninfo import make_conninfo

from experiments.tenant_reads.probe import COLUMNS, check, projection, read
from experiments.workspace_checks.__main__ import inputs
from experiments.workspace_checks.lab import Lab, docker
from jjamtong.platform.evidence.postgres import PREFIX, PostgresEvidenceStore
from jjamtong.platform.evidence.tenant_reader import provision_reader, revoke_reader
from jjamtong.tools.evidence_web.service import EvidenceWorkspace


def check_catalog(response, expected):
    status, body = response
    if not isinstance(body, dict):
        raise AssertionError("Missing catalog response")
    if expected is None:
        if (status != 403 or body.get("error") != "ACCESS_DENIED"
                or set(body) - {"error", "message"}):
            raise AssertionError("Expected an explicit denial without data")
        return
    if status != 200 or body.get("hasMore") is not False or not isinstance(body.get("snapshots"), list):
        raise AssertionError("Expected a complete catalog")
    try:
        check([(s["ref"]["tenant"], s["ref"]["run_id"], s["ref"]["index_sha256"])
               for s in body["snapshots"]], expected)
    except (KeyError, TypeError) as exc:
        raise AssertionError("Malformed snapshot reference") from exc


class RoleStore(PostgresEvidenceStore):
    def __init__(self, dsn, role):
        super().__init__(dsn)
        self.role = role

    def _connect(self):
        conn = super()._connect()
        try:
            with conn.transaction():
                conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(self.role)))
            return conn
        except Exception:
            conn.close()
            raise


def verify(lab, store, tenants, roles):
    expected = {tenant: projection(tenant, indices) for tenant, indices in tenants.items()}
    queries = {table: "SELECT " + columns + " FROM " + PREFIX + table
               for table, columns in COLUMNS.items()}
    with store._connect() as owner:
        for table, query in queries.items():
            check(read(owner, query), [row for rows in expected.values() for row in rows[table]])
        for role, (_, revoked) in roles.items():
            check(owner.execute("SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles WHERE rolname=%s",
                                (role,)).fetchall(), [(False, False, False)])
            for table in queries:
                check(owner.execute("SELECT has_table_privilege(%s,%s,'SELECT')",
                                    (role, PREFIX + table)).fetchall(), [(not revoked,)])
    requests = 0
    for role, (tenant, revoked) in roles.items():
        reader = RoleStore(store.dsn, role)
        with reader._connect() as conn:
            for table, query in queries.items():
                check(read(conn, query), None if revoked else expected[tenant][table])
        for requested in tenants:
            with lab.serve(EvidenceWorkspace(reader, requested)) as client:
                rows = expected[tenant]["analysis"] if requested == tenant else []
                check_catalog(client.get("/api/snapshots", {}), None if revoked else rows)
                requests += 1
    return requests, [{table: len(rows) for table, rows in tables.items()} for tables in expected.values()]


def restore(target, archive, roles):
    docker("exec", target._id, "createdb", "-U", "evidence", "-T", "template0", "restored")
    store = PostgresEvidenceStore(make_conninfo(target.store.dsn, dbname="restored"))
    command = ("exec", "-i", target._id, "pg_restore", "-U", "evidence", "-d", "restored",
               "--exit-on-error", "--single-transaction")
    try:
        docker(*command, data=archive)
    except CalledProcessError as exc:
        if not any(f'role "{role}" does not exist'.encode() in exc.stderr for role in roles):
            raise
    else:
        raise AssertionError("Unexpected restore without scoped roles")
    with store._connect() as conn:
        check(conn.execute("SELECT to_regnamespace(%s)", (PREFIX.rstrip("."),)).fetchall(), [(None,)])
        for role in roles:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS")
                         .format(sql.Identifier(role)))
    docker(*command, data=archive)
    return store


def run(indices):
    with Lab(indices).open() as source:
        other = "other-" + uuid4().hex
        if not source.store.publish(other, indices[0]):
            raise AssertionError("Expected a new tenant")
        tenants = {source.tenant: indices, other: indices[:1]}
        roles = {"reader_" + uuid4().hex: (tenant, revoked)
                 for tenant in tenants for revoked in (False, True)}
        with source.connect() as conn:
            for role, (tenant, revoked) in roles.items():
                provision_reader(conn, tenant, role)
                if revoked:
                    revoke_reader(conn, role)
        source_checks, before = verify(source, source.store, tenants, roles)
        archive = source.dump()
    with Lab([]).open() as target:
        restored = restore(target, archive, roles)
        target_checks, after = verify(target, restored, tenants, roles)
        return dict(before=before, after=after, missingRoles="rejected",
                    httpChecks=source_checks + target_checks)


if __name__ == "__main__":
    print(json.dumps(run(inputs(map(Path, sys.argv[1:])))))
