"""Check an HTTP reader across primary loss and reject an incomplete restore."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

from psycopg.conninfo import conninfo_to_dict, make_conninfo

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.platform.evidence.tenant_reader import revoke_reader
from jjamtong.tools.evidence_web.failover import FailoverReader
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import load
from .lab import Lab
from .readers import _login


def _source(client, expected):
    code, context = client.get("/api/context", {})
    if code != 200 or context.get("pinnedReadSource") != expected:
        raise AssertionError("Unexpected active evidence source")


def _compare(client, references):
    def check(case):
        route, params, expected = case
        if client.get(route, params) != (200, expected):
            raise AssertionError("Evidence changed during failover")

    with ThreadPoolExecutor(max_workers=min(6, len(references))) as pool:
        list(pool.map(check, references))


def _denied(client):
    status, body = client.get("/api/snapshots", {})
    if status != 403 or body.get("error") != "ACCESS_DENIED":
        raise AssertionError("An observed revocation must survive a primary outage")
    _source(client, "denied")


def run(lab):
    tenant = lab.tenant
    archive = lab.dump()
    cases = [(route, params, load._reference(lab, route, params, expected))
             for route, params, expected in load._cases(lab)]
    status, catalog = lab.get("/api/snapshots", {})
    if status != 200 or len(catalog["snapshots"]) != 2:
        raise AssertionError("Expected two primary runs")
    cases.append(("/api/snapshots", {}, catalog))
    with lab.restored(archive) as restored, Lab(lab.indices[:1]).open() as older:
        # Global roles are not included in pg_dump. Give each endpoint its own scoped login.
        primary, backup, partial = [_login(db, tenant)[1] for db in (lab, restored, older)]
        reader = FailoverReader(primary, backup, tenant)
        stale = FailoverReader(primary, partial, tenant)
        role, restricted = _login(lab, tenant)
        revoked = FailoverReader(restricted, backup, tenant)
        with lab.serve(EvidenceWorkspace(revoked, tenant, catalog=revoked)) as denied, \
                lab.serve(EvidenceWorkspace(reader, tenant, catalog=reader)) as client, \
                lab.serve(EvidenceWorkspace(stale, tenant, catalog=stale)) as rejected:
            _compare(client, cases)
            _source(client, "primary")
            with lab.connect() as admin:
                revoke_reader(admin, role)
            _denied(denied)
            start = perf_counter()
            lab.interrupt()
            _compare(client, cases)
            verified = perf_counter()
            _source(client, "standby")
            _denied(denied)
            code, body = rejected.get("/api/snapshots", {})
            if code != 409 or body.get("error") != "VERSION_MISMATCH" or stale.source != "primary":
                raise AssertionError("An incomplete catalog must prevent a switch")
            lab.restart()
            primary.dsn = make_conninfo(primary.dsn, port=conninfo_to_dict(lab.store.dsn)["port"])
            first = lab.indices[0]
            ref = SnapshotRef(tenant, first["analysisRunId"], first["indexSha256"])
            if primary.load(ref) != first:
                raise AssertionError("Restored primary is not readable by the original login")
            _compare(client, cases)
            _source(client, "standby")
    return {"matchesPerPhase": len(cases), "phases": ["primary", "standby", "standby"],
            "recoveredPrimaryReadable": True, "denialPreserved": True,
            "incompleteRejected": True, "interruptToVerifiedMs": round((verified - start) * 1000, 1)}
