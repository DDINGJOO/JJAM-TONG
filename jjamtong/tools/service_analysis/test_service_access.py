"""Exercise authority at dispatch, including real HTTPS and peer traversal."""
import json
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jjamtong.tools.evidence_web.accounts import Accounts, disable, set_password
from jjamtong.tools.evidence_web.server import WorkspaceServer
from jjamtong.tools.evidence_web.test_accounts import basic
from .__main__ import SERVICE_ROUTES, QUERY_CONTRACT
from .access import ServiceAccess
from . import test_federation


class ServiceAccessTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_federation.FederationWorkspaceTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.federation = self.fixture._workspace([self.fixture.member, self.fixture._valid_peer()])
        self.root = Path(self.fixture.tmp.name)
        self.path = self.root / "access.json"
        self.data = {"tenant": "tenant", "schema": "jjamtong.service-access.v1", "users": {
            "reader": {"runtime": True, "evidenceInputs": False, "peers": []},
            "source": {"runtime": False, "evidenceInputs": False, "peers": []},
            "operator": {"runtime": True, "evidenceInputs": True, "peers": ["peer"]}}}
        self.path.write_text(json.dumps(self.data))
        self.access = ServiceAccess(self.federation, self.path, self.federation)

    def test_fixed_policy_rejects_bad_and_ambiguous_grants(self):
        for data in ({**self.data, "tenant": "wrong"},
                     {**self.data, "users": {"reader": {"runtime": True}}},
                     {**self.data, "users": {"reader": {"runtime": 1, "evidenceInputs": False, "peers": []}}},
                     {**self.data, "users": {"reader": {"runtime": True, "evidenceInputs": False, "peers": ["unknown"]}}}):
            self.path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                ServiceAccess(self.federation, self.path, self.federation)
        self.path.write_text('{"users":{},' + json.dumps(self.data)[1:])
        with self.assertRaises(ValueError):
            ServiceAccess(self.federation, self.path, self.federation)
        self.assertIsNone(self.access.query_for("unknown", "summary"))
        self.assertIsNone(self.access.query_for("operator", "unexpected_route"))
        self.assertIsNone(self.access.query_for("source", "trace_integrity"))
        self.assertIsNone(self.access.query_for("reader", "collection_status"))
        self.assertIsNone(self.access.query_for("source", "summary"))
        self.path.write_text(json.dumps(self.data))
        self.assertIsNotNone(self.access.query_for("source", "summary"))
        with self.assertRaises(ValueError):
            WorkspaceServer(self.access, 0, query_for=self.access.query_for)

    def test_interleaved_users_cannot_reuse_each_others_peer_permissions(self):
        params = {"method_id": "handler", "trace_id": "b" * 32}
        direct = self.access.query_for("reader", "runtime_trace")
        expanded = self.access.query_for("operator", "federated_runtime_trace")
        with self.assertRaises(ValueError):
            direct(dict(params, readable_peers="peer"))
        self.assertEqual(2, len(expanded(params)["federation"]["members"]))
        self.fixture.store.queries.clear()
        limited = direct(params)
        self.assertEqual(["PEER_ACCESS_DENIED"], limited["federation"]["reasons"])
        self.assertNotIn("peer", json.dumps(limited))
        for route in ("federated_method", "federated_graph"):
            query = self.access.query_for("reader", route)
            result = query(dict(params, target_member_id="peer", target_method_id="handler"))
            self.assertEqual(["FEDERATION_TARGET_NOT_OBSERVED"], result["reasons"])
        self.assertEqual(["source"] * 3, [row[1] for row in self.fixture.store.queries])

    @unittest.skipUnless(shutil.which("openssl"), "local test certificate generator required")
    def test_https_registry_denial_and_visible_scope(self):
        cert, key = self.root / "localhost.pem", self.root / "key.pem"
        subprocess.run(("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)),
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_tls.load_cert_chain(cert, key)
        client_tls = ssl.create_default_context(cafile=str(cert))
        secret = secrets.token_hex(16)
        registry = self.root / "users.json"
        for name in self.data["users"]:
            set_password(registry, "tenant", name, secret)
        accounts = Accounts(registry, "tenant")
        with WorkspaceServer(self.access, 0, assets={}, routes=SERVICE_ROUTES, query_contract=QUERY_CONTRACT,
                             accounts=accounts, tls_context=server_tls, query_for=self.access.query_for) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def get(user, operation):
                    url = f"https://localhost:{server.server_port}/api/service/{operation}"
                    headers = {"X-JJAM-TONG-Query-Contract": QUERY_CONTRACT}
                    if user:
                        headers["Authorization"] = basic(user, secret)
                    try:
                        with urlopen(Request(url, headers=headers), timeout=10, context=client_tls) as response:
                            return response.status, json.load(response)
                    except HTTPError as error:
                        with error:
                            return error.code, json.load(error)

                trace = "runtime-trace?method_id=handler&trace_id=" + "b" * 32
                self.assertEqual(401, get(None, trace)[0])
                for user, operation in (("source", trace), ("reader", "evidence-inputs"),
                                        ("source", "runtime-context"), ("source", "runtime?username=operator")):
                    code, body = get(user, operation)
                    self.assertEqual((403, "ACCESS_DENIED"), (code, body["error"]))
                    self.assertEqual({"error", "message"}, set(body))
                self.assertEqual([], self.fixture.store.queries)
                code, body = get("reader", trace)
                self.assertEqual((200, "PARTIAL"), (code, body["federation"]["status"]))
                self.assertNotIn("peer", json.dumps(body))
                self.assertEqual(["source"], [row[1] for row in self.fixture.store.queries])
                self.assertEqual(2, len(get("operator", trace)[1]["federation"]["members"]))
                disable(registry, "tenant", "operator")
                self.assertEqual(401, get("operator", trace)[0])
            finally:
                server.shutdown()
                thread.join(timeout=5)
