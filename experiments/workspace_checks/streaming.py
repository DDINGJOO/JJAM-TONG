"""One disposable PostgreSQL physical standby, with an explicit replay barrier."""
from contextlib import ExitStack, contextmanager
from ipaddress import IPv4Address
import re
import secrets
import time

import psycopg
from psycopg import sql

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.platform.evidence.postgres import PREFIX, PostgresEvidenceStore
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import load
from .failover import _compare
from .lab import IMAGE, Lab, bound_port, docker, require_local_engine


def _id(raw):
    value = raw.decode().strip()
    if not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("Expected a Docker object ID")
    return value


def _address(container, name):
    value = docker("inspect", "--format", '{{(index .NetworkSettings.Networks "' + name + '").IPAddress}}',
                   container)
    return str(IPv4Address(value.decode().strip()))


def _wait(standby, query, args=(), timeout=15):
    deadline = time.monotonic() + timeout
    with standby.connect() as conn:
        conn.autocommit = True
        while time.monotonic() < deadline:
            if conn.execute(query, args).fetchone()[0] is True:
                return
            time.sleep(0.05)
    raise TimeoutError("Standby did not reach the expected replication state")


def commit_lsn(lab):
    """Return a primary flush position after the caller's commit."""
    with lab.connect() as conn:
        return conn.execute("SELECT pg_current_wal_flush_lsn()::text").fetchone()[0]


def wait_replay(standby, lsn, timeout=15):
    """Do not equate receiving WAL with replaying it into visible snapshots."""
    _wait(standby, "SELECT pg_is_in_recovery() AND pg_last_wal_replay_lsn() >= %s::pg_lsn",
          (lsn,), timeout)


def _remove_role(lab, role):
    # Lab.open owns the primary's final removal, including after an outage.
    if docker("inspect", "--format", "{{.State.Running}}", lab._id).strip() != b"true":
        return
    docker("exec", "--user", "postgres", lab._id, "sh", "-ec",
           'sed -i "/^host replication $1 /d" "$PGDATA/pg_hba.conf"', "cleanup", role)
    with lab.connect() as conn:
        conn.execute("SELECT pg_reload_conf()")
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@contextmanager
def replica(lab):
    """Follow only a running, disposable Lab primary. Never promote or route writes."""
    require_local_engine()
    if not isinstance(lab, Lab) or not re.fullmatch("[a-f0-9]{64}", getattr(lab, "_id", "")):
        raise ValueError("Expected an open disposable lab")
    if docker("inspect", "--format", '{{index .Config.Labels "jjamtong.workspace-check"}}',
              lab._id).strip() != b"true":
        raise ValueError("Expected a workspace-check container")
    port = bound_port(docker("port", lab._id, "5432/tcp"))
    if lab.store.dsn != f"postgresql://evidence:{lab._password}@127.0.0.1:{port}/evidence":
        raise ValueError("The primary must use its own disposable database")

    name = "evidence-" + secrets.token_hex(12)
    role, password = "stream_" + secrets.token_hex(12), secrets.token_hex(24)
    with ExitStack() as cleanup:
        network = _id(docker("network", "create", "--internal", name))
        cleanup.callback(docker, "network", "rm", network)
        docker("network", "connect", network, lab._id)
        cleanup.callback(docker, "network", "disconnect", "--force", network, lab._id)
        with lab.connect() as conn:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN REPLICATION NOSUPERUSER PASSWORD {}")
                         .format(sql.Identifier(role), sql.Literal(password)))
        cleanup.callback(_remove_role, lab, role)

        # Use the ordinary loopback port only for the local HTTP consumer.
        # Replication connects via the private network to the exact primary address.
        container = _id(docker(
            "create", "--pull=never", "--memory=384m", "--cpus=1", "--user", "postgres",
            "--label", "jjamtong.workspace-check=true", "-p", "127.0.0.1::5432",
            "--entrypoint", "sh", IMAGE, "-ec",
            'while [ ! -f /tmp/copied ]; do sleep 0.1; done; exec postgres -D "$PGDATA"'))
        cleanup.callback(docker, "rm", "-f", "-v", container)
        docker("start", container)
        docker("network", "connect", network, container)
        source, destination = _address(lab._id, name), _address(container, name)
        docker("exec", "--user", "postgres", "-i", lab._id, "sh", "-ec",
               'cat >> "$PGDATA/pg_hba.conf"',
               data=f"\nhost replication {role} {destination}/32 scram-sha-256\n".encode())
        with lab.connect() as conn:
            if not conn.execute("SELECT pg_reload_conf()").fetchone()[0]:
                raise RuntimeError("Could not enable the temporary replication rule")
        docker("exec", "-i", container, "sh", "-ec",
               'umask 077; cat > /tmp/stream.pass; chmod 700 "$PGDATA"; '
               'pg_basebackup -w -d "host=$1 user=$2 passfile=/tmp/stream.pass connect_timeout=5" '
               '-D "$PGDATA" -X stream -R -c fast; touch /tmp/copied',
               "bootstrap", source, role, data=f"{source}:5432:replication:{role}:{password}\n".encode())

        standby = Lab(lab.indices)
        standby._password, standby._id, standby.tenant = lab._password, container, lab.tenant
        standby.store = PostgresEvidenceStore(standby._ready())
        _wait(standby, "SELECT pg_is_in_recovery() AND EXISTS "
              "(SELECT 1 FROM pg_stat_wal_receiver WHERE status = 'streaming' AND sender_host = %s)", (source,))
        wait_replay(standby, commit_lsn(lab))
        with standby.serve(EvidenceWorkspace(standby.store, standby.tenant)) as client:
            standby.client = client
            standby.url, standby.capacity = client.url, client.capacity
            yield standby


def _check_read_only(standby):
    try:
        with standby.connect() as conn:
            conn.execute("DELETE FROM " + PREFIX + "analysis WHERE false")
    except psycopg.errors.ReadOnlySqlTransaction:
        return
    raise AssertionError("Expected PostgreSQL to reject writes on the standby")


def _check_lag(standby, lsn, ref):
    _wait(standby, "SELECT pg_last_wal_receive_lsn() >= %s::pg_lsn", (lsn,))
    with standby.connect() as conn:
        lag = conn.execute("SELECT pg_wal_lsn_diff(%s::pg_lsn, pg_last_wal_replay_lsn())", (lsn,)).fetchone()[0]
    if lag is None or lag <= 0 or standby.store.load(ref) is not None:
        raise AssertionError("Received but paused WAL should not expose a new commit")
    return int(lag)


def run(lab):
    first, second = lab.indices
    tenant = "replicated-" + secrets.token_hex(12)
    ref = SnapshotRef(tenant, first["analysisRunId"], first["indexSha256"])
    with replica(lab) as standby:
        _check_read_only(standby)
        with standby.connect() as conn:
            conn.execute("SELECT pg_wal_replay_pause()")
        _wait(standby, "SELECT pg_get_wal_replay_pause_state() = 'paused'")
        if not lab.store.publish(tenant, first):
            raise AssertionError("Expected a new commit after base backup")
        target = commit_lsn(lab)
        lag = _check_lag(standby, target, ref)
        resumed = time.monotonic()
        with standby.connect() as conn:
            conn.execute("SELECT pg_wal_replay_resume()")
        wait_replay(standby, target)
        if standby.store.load(ref) != first:
            raise AssertionError("First commit missing after replay")
        first_seen = time.monotonic()
        if not lab.store.publish(tenant, second):
            raise AssertionError("Expected a second commit while streaming")
        committed = time.monotonic()
        next_target = commit_lsn(lab)
        with lab.connect() as conn:
            if not conn.execute("SELECT %s::pg_lsn > %s::pg_lsn", (next_target, target)).fetchone()[0]:
                raise AssertionError("Second commit did not advance WAL")
        wait_replay(standby, next_target)
        caught_up = time.monotonic()
        with lab.serve(EvidenceWorkspace(lab.store, tenant)) as source, \
                standby.serve(EvidenceWorkspace(standby.store, tenant)) as follower:
            cases = [(route, params, load._reference(source, route, params, expected))
                     for route, params, expected in load._cases(source)]
            _compare(follower, cases)
            lab.interrupt()
            _compare(follower, cases)
            _check_read_only(standby)
    return {"streaming": True, "readOnly": True, "postBackupCommits": 2,
            "matchedResponses": len(cases), "matchesAfterPrimaryLoss": len(cases),
            "pausedLagBytes": lag, "resumeToVisibleMs": round(1000 * (first_seen - resumed), 1),
            "secondCommitToReplayCheckMs": round(1000 * (caught_up - committed), 1)}
