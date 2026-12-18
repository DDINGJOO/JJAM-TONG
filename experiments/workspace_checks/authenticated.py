"""Exercise a tenant reader over authenticated HTTPS and a live physical standby."""
from base64 import b64encode
from pathlib import Path
import secrets
import ssl
import subprocess
from tempfile import TemporaryDirectory

from psycopg.conninfo import conninfo_to_dict, make_conninfo

from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
from jjamtong.platform.evidence.streaming import StreamingReader
from jjamtong.platform.evidence.tenant_reader import revoke_reader
from jjamtong.tools.evidence_web.accounts import Accounts, disable, set_password
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import load, readers, streaming, sustained


def certificate(directory):
    """One ephemeral loopback test certificate. Do not modify system trust."""
    config, cert, key = (directory / filename for filename in ("openssl.cnf", "server.crt", "server.key"))
    config.write_text("[req]\nprompt=no\ndistinguished_name=subject\nx509_extensions=extensions\n"
                      "[subject]\nCN=127.0.0.1\n[extensions]\nsubjectAltName=IP:127.0.0.1\n"
                      "extendedKeyUsage=serverAuth\n")
    subprocess.run(["openssl", "req", "-new", "-newkey", "rsa:2048", "-sha256", "-x509", "-days", "1",
                    "-nodes", "-config", str(config), "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True, timeout=20)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    key.unlink()
    return tls, ssl.create_default_context(cafile=str(cert))


class SignedClient:
    def __init__(self, client, username, password):
        self.tenant, self.url = client.tenant, client.url
        self.capacity, self.indices = client.capacity, client.indices
        self._client = client
        self._header = "Basic " + b64encode(f"{username}:{password}".encode()).decode("ascii")

    def get(self, route, params):
        return self._client.get(route, params, authorization=self._header)


def _error(client, status, reason):
    code, body = client.get("/api/snapshots", {})
    if code != status or not isinstance(body, dict) or body.get("error") != reason or "snapshots" in body:
        raise AssertionError("Expected explicit " + reason)


def _match(client, cases):
    for route, params, expected in cases:
        if client.get(route, params) != (200, expected):
            raise AssertionError("Authenticated replica returned different evidence")


def run(lab, seconds=30, clients=4):
    # Pin the oracle to an independent, unrestricted primary read BEFORE starting replication.
    cases = [(route, params, load._reference(lab, route, params, expected))
             for route, params, expected in load._cases(lab)]
    role, primary = readers._login(lab, lab.tenant)
    with streaming.replica(lab) as replica, TemporaryDirectory() as folder:
        directory = Path(folder)
        registry = directory / "readers.json"
        tls, client_tls = certificate(directory)
        password = secrets.token_urlsafe(32)
        set_password(registry, lab.tenant, "operator", password)
        port = conninfo_to_dict(replica.store.dsn)["port"]
        follower = PostgresEvidenceStore(make_conninfo(primary.dsn, port=port))
        workspace = EvidenceWorkspace(StreamingReader(primary, follower), lab.tenant)
        with lab.serve(workspace, accounts=Accounts(registry, lab.tenant), tls=tls, client_tls=client_tls) as http:
            _error(http, 401, "AUTHENTICATION_REQUIRED")
            operator = SignedClient(http, "operator", password)
            code, context = operator.get("/api/context", {})
            if (code != 200 or context.get("authenticatedUser") != "operator"
                    or context.get("readSource") != "streaming-replica"):
                raise AssertionError("Missing user or replica identity")
            _match(operator, cases)
            summary = sustained.run(operator, seconds=seconds, clients=clients)
            disable(registry, lab.tenant, "operator")
            _error(operator, 401, "AUTHENTICATION_REQUIRED")
            replacement = secrets.token_urlsafe(32)
            set_password(registry, lab.tenant, "operator", replacement)
            _error(operator, 401, "AUTHENTICATION_REQUIRED")
            renewed = SignedClient(http, "operator", replacement)
            _match(renewed, cases)
            # While replay is paused the replica still has the old grants. Do not read past the barrier.
            with replica.connect() as conn:
                conn.execute("SELECT pg_wal_replay_pause()")
            streaming._wait(replica, "SELECT pg_get_wal_replay_pause_state() = 'paused'")
            with lab.connect() as conn:
                revoke_reader(conn, role)
            _error(renewed, 503, "REPLICA_NOT_READY")
            with replica.connect() as conn:
                conn.execute("SELECT pg_wal_replay_resume()")
            streaming.wait_replay(replica, streaming.commit_lsn(lab))
            _error(renewed, 403, "ACCESS_DENIED")
    return {"load": summary, "primaryMatchesPerPhase": len(cases), "anonymous": 401, "disabled": 401,
            "previousPassword": 401, "pendingRevocation": 503, "revoked": 403}
