"""Two independent database logins, each attached to one scoped reader."""
import secrets
from uuid import uuid4

from psycopg import sql
from psycopg.conninfo import make_conninfo

from jjamtong.platform.evidence.postgres import PREFIX, PostgresEvidenceStore
from jjamtong.platform.evidence.tenant_reader import provision_reader, revoke_reader
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import load


def _login(lab, tenant):
    role, login = "reader_" + uuid4().hex, "login_" + uuid4().hex
    password = secrets.token_hex(24)
    with lab.connect() as admin:
        provision_reader(admin, tenant, role)
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
            sql.Identifier(login), sql.Literal(password)))
        admin.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(role), sql.Identifier(login)))
    return role, PostgresEvidenceStore(make_conninfo(lab.store.dsn, user=login, password=password))


def _rows(lab, tenant, store):
    counts = {}
    with lab.connect() as owner, store._connect() as reader:
        for table in ("analysis", "method", "call"):
            query = "SELECT tenant_id, run_id, count(*) FROM " + PREFIX + table
            group = " GROUP BY tenant_id, run_id ORDER BY run_id"
            expected = owner.execute(query + " WHERE tenant_id=%s" + group, (tenant,)).fetchall()
            actual = reader.execute(query + group).fetchall()
            if not expected or actual != expected:
                raise AssertionError("Incorrect row scope for " + table)
            counts[table] = sum(row[2] for row in actual)
    return counts


def _catalog(client, indices):
    status, body = client.get("/api/snapshots", {})
    expected = sorted((client.tenant, i["analysisRunId"], i["indexSha256"]) for i in indices)
    if status != 200 or body["hasMore"] or expected != sorted(
            (s["ref"]["tenant"], s["ref"]["run_id"], s["ref"]["index_sha256"]) for s in body["snapshots"]):
        raise AssertionError("Unexpected catalog for restricted login")


def _unpublished(route, status, body):
    if route == "/api/graph":
        if (status == 200 and body.get("status") == "UNRESOLVED"
                and body.get("reasons") == ["HISTORY_NOT_COLLECTED"]
                and body.get("methods") == [] and body.get("calls") == []
                and body.get("coverage") == {} and body.get("diagnostics") is None):
            return
    elif status == 404 and body.get("error") == "HISTORY_NOT_COLLECTED":
        return
    raise AssertionError("Expected an unpublished run in the second organization")


def run(lab):
    other = "tenant-" + uuid4().hex
    if not lab.store.publish(other, lab.indices[0]):
        raise AssertionError("Expected a distinct organization")
    role, first = _login(lab, lab.tenant)
    _, second = _login(lab, other)
    counts = [_rows(lab, lab.tenant, first), _rows(lab, other, second)]
    queries = [("/api/snapshots", {})]
    for route, params, expected in load._cases(lab):
        load._reference(lab, route, params, expected)
        queries.append((route, params))
        if route == "/api/graph":
            queries.append(("/api/methods", {k: params[k] for k in ("run_id", "index_sha256", "analyzer")}))
    with lab.serve(EvidenceWorkspace(first, lab.tenant)) as a, lab.serve(EvidenceWorkspace(second, other)) as b:
        _catalog(a, lab.indices)
        _catalog(b, lab.indices[:1])
        for route, params in queries:
            status, expected = lab.get(route, params)
            if status != 200 or a.get(route, params) != (200, expected):
                raise AssertionError("Scoped and owner HTTP responses differ")
            if params.get("run_id") == lab.indices[1]["analysisRunId"]:
                _unpublished(route, *b.get(route, params))
        with lab.connect() as admin:
            revoke_reader(admin, role)
        for route, params in queries:
            status, body = a.get(route, params)
            if status != 403 or body.get("error") != "ACCESS_DENIED":
                raise AssertionError("Revoked read must report an explicit permission error")
        _catalog(b, lab.indices[:1])
    return {"visibleRows": counts, "matched": len(queries), "deniedAfterRevoke": len(queries),
            "otherCatalogPreserved": True}
