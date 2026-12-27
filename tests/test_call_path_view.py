"""Authenticated, loopback-only regression tests for the Java path viewer."""
import base64
import http.client
import json
import os
from pathlib import Path
import ssl
import sys
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from jjamtong.apps.call_path_view import __main__ as app
from jjamtong.tools.evidence_web import accounts
from tests import test_static_call_paths as fixture


class PathView(unittest.TestCase):
    def setUp(self):
        self.sample = fixture.StaticCallPaths()
        self.sample.setUp()
        self.addCleanup(self.sample.doCleanups)
        self.path = self.sample.path
        self.approved = self.sample.publish()
        self.grant = self.path.with_name("approval.json")
        self.grant.write_bytes(fixture.canonical(self.approved))
        self.view = app.View("local", "reader", self.grant, self.path)

    def serve(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.registry = root / "users"
        self.password = os.urandom(16).hex()
        for name in ("reader", "other"):
            accounts.set_password(self.registry, "local", name, self.password)
        key, cert = root / "key", root / "cert"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", key, "-out", cert], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        server = app.make_server(self.view, app.ViewAccounts(self.registry, "local"), tls, 0)
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(.02,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def get(self, url, user="reader", status=200):
        connection = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=5,
                                                context=ssl._create_unverified_context())
        try:
            token = base64.b64encode((user + ":" + self.password).encode()).decode()
            connection.request("GET", url, headers={"Authorization": "Basic " + token})
            response = connection.getresponse()
            data = response.read()
            self.assertEqual(response.status, status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertNotIn(b"/private/", data)
            if status == 403:
                self.assertIsNone(response.getheader("WWW-Authenticate"))
                self.assertEqual(set(json.loads(data)), {"error", "message"})
            return json.loads(data)
        finally:
            connection.close()

    def test_https_paths_and_independent_revocations(self):
        self.serve()
        sample = self.sample
        listing = self.get("/api/methods")
        def route(end):
            return "/api/paths?" + urlencode({"publication": listing["analysisSha256"],
                "from": listing["methods"].index(sample.start), "to": listing["methods"].index(end)})
        url = route(sample.end)
        self.assertEqual(len(self.get("/api/methods?search=save")["methods"]), 2)
        result = self.get(url)
        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(len(fixture.paths(result, "wala")), 2)
        self.assertEqual(fixture.paths(result, "wala")[1]["edges"], [{"kind": "possible-call"}] * 2)
        for end in (sample.mixed, sample.overload):
            self.assertEqual(self.get(route(end))["status"], "NO_PATH")
        self.get(url + "&analysis=other", status=400)
        self.get("/api/methods?offset=1&offset=2", status=400)
        with patch.object(os, "open", wraps=os.open) as opened:
            self.get(url, "other", 403)
            self.grant.chmod(0o666)
            self.get(url, status=403)
            self.grant.chmod(0o600)
            self.grant.parent.chmod(0o777)
            self.get(url, status=403)
            self.grant.parent.chmod(0o700)
            self.grant.unlink()
            for target in (url, "/api/methods"):
                self.get(target, status=403)
            self.grant.write_bytes(fixture.canonical(self.approved))
            accounts.disable(self.registry, "local", "reader")
            for target in (url, "/api/methods"):
                self.get(target, status=403)
            self.assertFalse(any(Path(c.args[0]) == self.path for c in opened.call_args_list))

    def test_long_unicode_references_bound_to_publication(self):
        sample = self.sample
        sample.start["name"] = "가" * 1100
        sample.body["tools"]["wala"]["methods"][0].update(sample.start)
        self.grant.write_bytes(fixture.canonical(sample.publish()))
        self.view = app.View("local", "reader", self.grant, self.path)
        self.serve()
        start = self.get("/api/methods?search=Launch")
        end = self.get("/api/methods?search=save")
        params = {"from": start["indices"][start["methods"].index(sample.start)],
                  "to": end["indices"][end["methods"].index(sample.end)], "publication": start["analysisSha256"]}
        def query(fields):
            url = "/api/paths?" + urlencode(fields)
            self.assertLess(len(url), 160)
            return self.get(url)
        self.assertGreater(len(urlencode(sample.start)), 8192)
        self.assertEqual(fixture.paths(query(params), "wala")[0]["methods"][0], sample.start)
        self.assertEqual(query(dict(params, publication="0"*64))["status"], "MISMATCH")
        self.assertEqual(query(dict(params, to=100000))["status"], "UNKNOWN")
        self.assertEqual(query(dict(params, to=-1))["status"], "UNSUPPORTED")

    def test_method_pages_and_provenance(self):
        sample = self.sample
        extra = [fixture.method("sample.more.Nested", f"read{i:03}") for i in range(61)]
        sample.body["tools"]["javaparser"]["methods"].extend(extra)
        def page(offset=0):
            return app.reader.method_page(self.path, sample.publish(), "Nested", offset)
        self.assertEqual(page()["methods"], extra[:60])
        self.assertTrue(page()["more"])
        self.assertEqual(page(60)["methods"], extra[60:])
        self.assertFalse(page(60)["more"])
        self.assertEqual(page(120)["methods"], [])
        sample.body["tools"]["wala"]["unresolved"].append({"reason":"reflection-target-not-inferred"})
        self.assertEqual(page()["reasons"], {"wala":["reflection-target-not-inferred"]})
        self.assertEqual(self.view.methods({})["status"], "MISMATCH")
        del sample.body["metadata"]
        self.assertEqual(page()["status"], "UNKNOWN")
        sample.body["schema"] = "other"
        self.assertEqual(page()["status"], "UNSUPPORTED")

    def test_replaced_grant_and_file_boundaries(self):
        for raw in (b"{}", b"[" * 2000, b" " * (app.MAX_GRANT + 1),
                    fixture.canonical(dict(self.approved, configSha256="a"*64)),
                    b'{"scope":null,' + fixture.canonical(self.approved)[1:]):
            self.grant.write_bytes(raw)
            self.assertIsNone(self.view.query_for("reader", "methods"))
        self.grant.unlink()
        self.grant.symlink_to(self.path)
        self.assertIsNone(app.grant(self.grant))
        self.grant.unlink()
        os.mkfifo(self.grant)
        self.assertIsNone(app.grant(self.grant))
        other = self.path.rename(self.path.with_name("other"))
        self.path.symlink_to(other)
        self.assertEqual(self.view.methods({})["status"], "UNKNOWN")

    def test_large_shared_suffix_preserves_complete_paths_and_both_limits(self):
        sample = self.sample
        owner = "sample." + "가" * 4000
        start = fixture.method(owner, "entry")
        forks = [fixture.method(owner, f"branch{i}") for i in range(21)]
        tail = [fixture.method(owner, f"tail{i}") for i in range(10)]
        methods = [start, *forks, *tail]
        pairs = [(start, fork) for fork in forks] + [(fork, tail[0]) for fork in forks]
        pairs.extend(zip(tail, tail[1:]))
        for name, tool in sample.body["tools"].items():
            kind = "declared-call" if name == "javaparser" else "possible-call"
            tool.update(methods=[dict(key, reachable=True) for key in methods],
                        calls=[dict(kind=kind, caller=a, target=b) for a, b in pairs])
        self.grant.write_bytes(fixture.canonical(sample.publish()))
        self.view = app.View("local", "reader", self.grant, self.path)
        self.serve()
        listing = self.get("/api/methods")
        params = {"from": listing["methods"].index(start), "to": listing["methods"].index(tail[-1]),
                  "publication": listing["analysisSha256"]}
        result = self.get("/api/paths?" + urlencode(params))
        self.assertEqual(result["status"], "PARTIAL")
        for name, graph in result["analyzers"].items():
            self.assertEqual(graph["source"]["analyzer"], name)
            self.assertEqual(graph["status"], "PARTIAL")
            self.assertEqual(set(graph["reasons"]), {"PATH_LIMIT", "DISPLAY_BYTE_LIMIT"})
            self.assertTrue(0 < len(graph["paths"]) < 20)
            for path in graph["paths"]:
                self.assertEqual(path["methods"][2:], tail)
                self.assertEqual(len(path["edges"]), 11)

    @unittest.skipUnless(sys.platform == "darwin", "Darwin extended ACL")
    def test_extended_acl_denies_before_publication_read(self):
        self.serve()
        for target in (self.grant, self.grant.parent, self.registry, self.registry.parent):
            with self.subTest(target=target.name):
                subprocess.run(["/bin/chmod", "+a", "everyone allow write", target], check=True)
                try:
                    with patch.object(os, "open", wraps=os.open) as opened:
                        self.get("/api/methods", status=403)
                        self.assertFalse(any(Path(c.args[0]) == self.path for c in opened.call_args_list))
                finally:
                    subprocess.run(["/bin/chmod", "-N", target], check=True)
                self.assertEqual(app.grant(self.grant), self.approved)

    def test_registry_replacement_uses_checked_snapshot(self):
        self.serve()
        disabled = self.registry.with_name("disabled")
        disabled.write_bytes(self.registry.read_bytes())
        disabled.chmod(0o600)
        accounts.disable(disabled, "local", "reader")
        saved = self.registry.with_name("original")
        original_read = app._read_registry

        def swap_during_read(stream, tenant):
            self.registry.rename(saved)
            disabled.rename(self.registry)
            try:
                self.assertTrue(os.path.samestat(os.fstat(stream.fileno()), saved.stat()))
                return original_read(stream, tenant)
            finally:
                self.registry.rename(disabled)
                saved.rename(self.registry)

        with patch.object(app, "_read_registry", side_effect=swap_during_read) as read:
            registry = app.ViewAccounts(self.registry, "local")
            token = base64.b64encode(("reader:" + self.password).encode()).decode()
            self.assertEqual(registry.authenticate("Basic " + token), "reader")
            self.assertEqual(read.call_count, 2)
        disabled.replace(self.registry)
        self.assertIsNone(registry.authenticate("Basic " + token))
