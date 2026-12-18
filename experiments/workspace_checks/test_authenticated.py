"""Exercise the HTTPS user boundary and the two distinct replication modes."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import secrets
import ssl
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jjamtong.platform.evidence.streaming import StreamingReader
from jjamtong.platform.evidence.test_contracts import sample
from jjamtong.apps.web import __main__ as web
from jjamtong.tools.evidence_web.accounts import Accounts, set_password
from jjamtong.tools.evidence_web.preview_store import PreviewStore
from jjamtong.tools.evidence_web.server import Handler, WorkspaceServer
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import __main__ as checks
from .authenticated import SignedClient, certificate
from .lab import Lab


class HTTPSChecks(unittest.TestCase):
    def test_browser_cancel_before_get_closes_only_the_connection(self):
        handler = Handler.__new__(Handler)
        with patch("http.server.BaseHTTPRequestHandler.handle", side_effect=ConnectionResetError()):
            handler.handle()
        self.assertTrue(handler.close_connection)
        with patch("http.server.BaseHTTPRequestHandler.handle", side_effect=RuntimeError()), \
                self.assertRaises(RuntimeError):
            handler.handle()

    def test_no_plaintext_or_mismatched_tenant(self):
        workspace = SimpleNamespace(tenant="group-a")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        for accounts, tls in ((workspace, None), (None, context), (SimpleNamespace(tenant="group-b"), context)):
            with self.assertRaises(ValueError):
                WorkspaceServer(workspace, 0, accounts=accounts, tls_context=tls)

    def test_browser_challenge_and_named_principal(self):
        lab = Lab([sample()])
        store = PreviewStore(lab.tenant, lab.indices)
        workspace = EvidenceWorkspace(store, lab.tenant, catalog=store)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.json"
            password = secrets.token_urlsafe(31)
            set_password(path, lab.tenant, "local-user", password)
            server_tls, client_tls = certificate(Path(folder))
            with lab.serve(workspace, accounts=Accounts(path, lab.tenant),
                           tls=server_tls, client_tls=client_tls) as client:
                for route in ("/", "/app.js", "/api/context", "/api/snapshots"):
                    conn = http.client.HTTPSConnection("127.0.0.1", client._port, context=client_tls, timeout=5)
                    with self.subTest(route=route), closing(conn):
                        conn.request("GET", route, headers={"Origin": client.url})
                        response = conn.getresponse()
                        self.assertEqual(401, response.status)
                        self.assertIn("Basic", response.getheader("WWW-Authenticate"))
                        self.assertEqual("no-store", response.getheader("Cache-Control"))
                        body = json.loads(response.read())
                        self.assertEqual("AUTHENTICATION_REQUIRED", body["error"])
                        self.assertNotIn("tenant", body)
                signed = SignedClient(client, "local-user", password)
                status, body = signed.get("/api/context", {})
                self.assertEqual(200, status)
                self.assertEqual("local-user", body["authenticatedUser"])
                self.assertNotIn(password, json.dumps(body))

    def test_command_modes_do_not_silently_fall_back(self):
        env = {"JJAMTONG_EVIDENCE_DSN": "primary", "JJAMTONG_EVIDENCE_REPLICA_DSN": "standby"}
        with patch.dict(os.environ, env, clear=True), patch("sys.stderr"), patch("sys.stdout"), \
                patch.object(web, "WorkspaceServer") as server:
            base = ["workspace", "--tenant", "test"]
            for options in (["--accounts", "path"], ["--tls-cert", "path", "--tls-key", "path"],
                            ["--streaming-replica", "--pinned-standby"]):
                with patch("sys.argv", base + options), self.assertRaises(SystemExit):
                    web.main()
            for target in ("", "primary"):
                with patch.dict(os.environ, {"JJAMTONG_EVIDENCE_REPLICA_DSN": target}), \
                        patch("sys.argv", base + ["--streaming-replica"]), self.assertRaises(SystemExit):
                    web.main()
            server.assert_not_called()
            with patch("sys.argv", base + ["--streaming-replica"]):
                web.main()
            self.assertIsInstance(server.call_args.args[0].store, StreamingReader)

    def test_reject_ignored_or_unbounded_load_options_before_starting_database(self):
        with patch("sys.stderr"), patch.object(checks, "inputs") as inputs:
            for options in (["--scenario", "streaming", "--seconds", "30"], ["--seconds", "3601"],
                            ["--clients", "0"], ["--clients", "25"]):
                with patch("sys.argv", ["checks", "index1", "index2"] + options), self.assertRaises(SystemExit):
                    checks.main()
            inputs.assert_not_called()
