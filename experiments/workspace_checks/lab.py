"""One private PostgreSQL container and loopback HTTP consumer per scenario."""
from contextlib import contextmanager
import http.client
import json
import os
import re
import secrets
import subprocess
import threading
import time
from urllib.parse import urlencode

import psycopg

from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
from jjamtong.tools.evidence_web.server import MAX_CONCURRENT_REQUESTS, WorkspaceServer
from jjamtong.tools.evidence_web.service import EvidenceWorkspace

IMAGE = "postgres:17.11"


def docker(*args, data=None, env=None):
    return subprocess.run(["docker", *args], input=data, env=env, check=True,
                          capture_output=True, timeout=60).stdout


def require_local_engine():
    endpoint = os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else None
    if not endpoint:
        endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").decode().strip()
    if not endpoint.startswith("unix://"):
        raise ValueError("These experiments require a local Docker socket")


def bound_port(binding):
    match = re.fullmatch(rb"127\.0\.0\.1:([0-9]{1,5})", binding.strip())
    if not match or not 1 <= int(match[1]) <= 65535:
        raise ValueError("Expected one loopback PostgreSQL port")
    return int(match[1])


class WorkspaceClient:
    def __init__(self, server, indices, client_tls=None):
        self.tenant = server.workspace.tenant
        self.indices = indices
        self.capacity = server.max_concurrent_requests
        self._port = server.server_port
        self._tls = client_tls
        self.url = f"{server.scheme}://127.0.0.1:{self._port}"

    def get(self, route, params, *, authorization=None):
        headers = {}
        if self._tls:
            conn = http.client.HTTPSConnection("127.0.0.1", self._port, timeout=10, context=self._tls)
            if authorization:
                headers["Authorization"] = authorization
        elif authorization:
            raise ValueError("Authentication requires HTTPS")
        else:
            conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        try:
            conn.request("GET", route + "?" + urlencode(params), headers=headers)
            response = conn.getresponse()
            body = response.read()
            if response.status == 503 and not body:
                return 503, None
            return response.status, json.loads(body)
        finally:
            conn.close()


class Lab:
    tenant = "workspace-lab"

    def __init__(self, indices):
        self.indices = indices
        self._password = secrets.token_hex(20)

    def _ready(self):
        port = bound_port(docker("port", self._id, "5432/tcp"))
        dsn = f"postgresql://evidence:{self._password}@127.0.0.1:{port}/evidence"
        deadline = time.monotonic() + 40
        while True:
            try:
                with psycopg.connect(dsn, connect_timeout=2) as conn:
                    conn.execute("SELECT 1")
                return dsn
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Disposable database did not become ready") from None
                time.sleep(0.15)

    @contextmanager
    def open(self, archive=None):
        require_local_engine()
        # Create first so even a failed startup can be cleaned up by exact container ID.
        container = docker("create", "--pull=never", "--memory=384m", "--cpus=1",
                           "--label", "jjamtong.workspace-check=true", "-p", "127.0.0.1::5432",
                           "-e", "POSTGRES_USER=evidence", "-e", "POSTGRES_DB=evidence",
                           "-e", "POSTGRES_PASSWORD", IMAGE,
                           env=dict(os.environ, POSTGRES_PASSWORD=self._password)).decode().strip()
        if not re.fullmatch("[a-f0-9]{64}", container):
            raise ValueError("Docker did not return a container ID")
        self._id = container
        try:
            docker("start", container)
            self.store = PostgresEvidenceStore(self._ready())
            if archive is None:
                self.store.initialize()
                for index in self.indices:
                    if not self.store.publish(self.tenant, index):
                        raise RuntimeError("Duplicate fixture in a new database")
            else:
                docker("exec", "-i", container, "pg_restore", "--exit-on-error",
                       "--single-transaction", "-U", "evidence", "-d", "evidence", data=archive)
            with self.serve(EvidenceWorkspace(self.store, self.tenant)) as client:
                self.client = client
                self.capacity, self.url = client.capacity, client.url
                yield self
        finally:
            docker("rm", "-f", "-v", container)

    @contextmanager
    def serve(self, workspace, capacity=MAX_CONCURRENT_REQUESTS, *, accounts=None, tls=None, client_tls=None):
        with WorkspaceServer(workspace, 0, max_concurrent_requests=capacity,
                             accounts=accounts, tls_context=tls) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                yield WorkspaceClient(server, self.indices, client_tls)
            finally:
                server.shutdown()
                thread.join()

    def connect(self):
        return self.store._connect()

    def get(self, route, params):
        return self.client.get(route, params)

    def dump(self):
        return docker("exec", self._id, "pg_dump", "-Fc", "-U", "evidence", "evidence")

    def restored(self, archive):
        if not isinstance(archive, bytes) or not archive.startswith(b"PGDMP"):
            raise ValueError("Expected a PostgreSQL custom archive")
        return Lab(self.indices).open(archive)

    def interrupt(self):
        # Only the database created above is interrupted. The HTTP process stays up.
        docker("kill", "--signal=KILL", self._id)

    def restart(self):
        docker("start", self._id)
        dsn = self._ready()
        changed = dsn != self.store.dsn
        self.store.dsn = dsn
        return changed
