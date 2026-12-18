"""Compare tenant selection with PostgreSQL grants and an experimental row policy.

Run only on a dedicated, disposable lab. The role, grants and policy on the
analysis table exist only inside one rolled-back administrative transaction.
"""
from uuid import uuid4

from psycopg import sql
from psycopg.errors import InsufficientPrivilege

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.platform.evidence.postgres import PREFIX

SCHEMA = sql.Identifier(PREFIX.rstrip("."))
TABLE = sql.Identifier(PREFIX.rstrip("."), "analysis")
READ = sql.SQL("SELECT tenant_id, run_id, index_sha256 FROM {}").format(TABLE)


def _denied(conn, statement):
    # A failed statement aborts its savepoint, not the enclosing role exercise.
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(statement)
    except InsufficientPrivilege:
        return
    raise AssertionError("PostgreSQL allowed an operation without the required grant")


def _require_rows(conn, expected):
    rows = conn.execute(READ).fetchall()
    if sorted(rows) != sorted(expected):
        raise AssertionError("Unexpected evidence rows for the current database role")


def _exercise_role(conn, tenant, own, other):
    name = "evidence_check_" + uuid4().hex
    role = sql.Identifier(name)
    assume = sql.SQL("SET LOCAL ROLE {}").format(role)
    with conn.transaction(force_rollback=True):
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(SCHEMA, role))
        conn.execute(assume)
        _denied(conn, READ)
        conn.execute("RESET ROLE")

        conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(TABLE, role))
        conn.execute(assume)
        # Table-level SELECT alone applies to both tenant labels.
        _require_rows(conn, own + other)
        _denied(conn, sql.SQL("UPDATE {} SET coverage = coverage WHERE false").format(TABLE))
        conn.execute("RESET ROLE")

        conn.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(TABLE))
        conn.execute(sql.SQL("CREATE POLICY lab_read ON {} FOR SELECT TO {} USING (tenant_id = {})")
                     .format(TABLE, role, sql.Literal(tenant)))
        conn.execute(assume)
        _require_rows(conn, own)
        conn.execute("RESET ROLE")

        conn.execute(sql.SQL("REVOKE SELECT ON {} FROM {}").format(TABLE, role))
        conn.execute(assume)
        _denied(conn, READ)
    # Check the original administrative connection after the rollback.
    _require_rows(conn, own + other)
    if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone() is not None:
        raise AssertionError("Experimental role survived rollback")
    if conn.execute("SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass",
                    (PREFIX + "analysis",)).fetchone() != (False,):
        raise AssertionError("Expected the original local schema after rollback")


def _check_catalog(lab, other_tenant, own):
    status, response = lab.get("/api/snapshots", {})
    if status != 200 or response["hasMore"]:
        raise AssertionError("Expected the complete local catalog")
    refs = [item["ref"] for item in response["snapshots"]]
    if sorted((r["tenant"], r["run_id"], r["index_sha256"]) for r in refs) != sorted(own):
        raise AssertionError("HTTP catalog differs from the configured tenant")
    status, response = lab.get("/api/snapshots", {"tenant": other_tenant})
    if status != 400 or response.get("error") != "INVALID_QUERY" or "snapshots" in response:
        raise AssertionError("The local catalog must reject a caller-supplied tenant")


def run(lab):
    """Measure application scoping and disposable SQL policy behavior separately."""
    first, second = lab.indices
    own = [(lab.tenant, index["analysisRunId"], index["indexSha256"]) for index in lab.indices]
    if own[0][1] == own[1][1] or own[0][2] == own[1][2]:
        raise ValueError("Two distinct snapshots required")
    other_tenant = "other-" + uuid4().hex
    other = [(other_tenant, *own[0][1:])]
    if not lab.store.publish(other_tenant, first):
        raise AssertionError("Expected a fresh tenant in the disposable database")
    # Reuse one run in both tenants, leaving the second visible only in the first.
    if (lab.store.load(SnapshotRef(*other[0])) != first
            or lab.store.load(SnapshotRef(*own[1])) != second
            or lab.store.load(SnapshotRef(other_tenant, *own[1][1:])) is not None):
        raise AssertionError("Snapshot selection crossed tenant boundaries")
    _check_catalog(lab, other_tenant, own)
    with lab.connect() as conn:
        _exercise_role(conn, lab.tenant, own, other)
    return {
        "tenantSelection": {"catalogRows": len(own), "callerTenantRejected": True,
                            "missingInOtherTenant": True},
        "temporaryAnalysisTablePolicy": {
            "readDeniedBeforeGrant": True, "readDeniedAfterRevocation": True,
            "updateDenied": True, "rowsWithSelect": len(own + other),
            "rowsWithRowPolicy": len(own), "rolledBack": True,
        },
        "applicationAuthenticationTested": False,
    }
