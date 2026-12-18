"""Compare projected evidence reads in a disposable two-tenant lab."""
from collections import Counter
import json
from pathlib import Path
import sys
from uuid import uuid4

from psycopg import sql
from psycopg.errors import InsufficientPrivilege

from experiments.workspace_checks.__main__ import inputs
from experiments.workspace_checks.lab import Lab
from jjamtong.platform.evidence.contracts import prepare
from jjamtong.platform.evidence.postgres import PREFIX


COLUMNS = {
    "analysis": "tenant_id, run_id, index_sha256",
    "method": "tenant_id, run_id, analyzer, symbol",
    "call": "tenant_id, run_id, analyzer, ordinal, caller, target",
}


def read(conn, statement):
    try:
        with conn.transaction(force_rollback=True):
            return conn.execute(statement).fetchall()
    except InsufficientPrivilege:
        return None


def check(actual, expected):
    if actual is None or expected is None:
        if actual is not expected:
            raise AssertionError("Unexpected permission outcome")
    elif Counter(actual) != Counter(expected):
        raise AssertionError("Unexpected evidence rows")


def projection(tenant, indices):
    rows = {name: [] for name in COLUMNS}
    for index in indices:
        key = tenant, index["analysisRunId"]
        rows["analysis"].append((*key, index["indexSha256"]))
        for analyzer, graph in prepare(index).items():
            rows["method"].extend((*key, analyzer, node) for node in graph["nodes"])
            rows["call"].extend((*key, analyzer, ordinal, source, target)
                                for ordinal, source, target, _ in graph["edges"])
    return rows


def exercise(conn, tenant, own, other, foreign):
    name = "reader_" + uuid4().hex
    role = sql.Identifier(name)
    assume = sql.SQL("SET LOCAL ROLE {}").format(role)
    schema = sql.Identifier(PREFIX.rstrip("."))
    results = {}
    with conn.transaction(force_rollback=True):
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, role))
        for table, columns in COLUMNS.items():
            relation = sql.Identifier(PREFIX.rstrip("."), table)
            query = sql.SQL("SELECT {} FROM {}").format(sql.SQL(columns), relation)
            filtered = query + sql.SQL(" WHERE tenant_id = {}").format(sql.Literal(other))
            both = own[table] + foreign[table]
            if not own[table] or not foreign[table]:
                raise ValueError("Both tenants need evidence in every table")
            check(read(conn, query), both)
            conn.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(relation))
            conn.execute(sql.SQL("CREATE POLICY scoped ON {} FOR SELECT TO {} USING (tenant_id = {})")
                         .format(relation, role, sql.Literal(tenant)))
            conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(relation, role))
            conn.execute(assume)
            visible = read(conn, query)
            check(visible, own[table])
            hidden = read(conn, filtered)
            check(hidden, [])
            conn.execute("RESET ROLE")
            conn.execute(sql.SQL("REVOKE SELECT ON {} FROM {}").format(relation, role))
            conn.execute(assume)
            check(read(conn, query), None)
            check(read(conn, filtered), None)
            conn.execute("RESET ROLE")
            results[table] = dict(visible=len(visible), foreign=len(hidden), revoked="denied")
    check(conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchall(), [])
    return results


def run(indices):
    with Lab(indices).open() as lab:
        other = "second-" + uuid4().hex
        if not lab.store.publish(other, indices[0]):
            raise AssertionError("Expected a new organization")
        first = projection(lab.tenant, indices)
        second = projection(other, indices[:1])
        with lab.connect() as conn:
            return [exercise(conn, lab.tenant, first, other, second),
                    exercise(conn, other, second, lab.tenant, first)]


if __name__ == "__main__":
    print(json.dumps(run(inputs(map(Path, sys.argv[1:])))))
