import hashlib
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from jjamtong.tools.evidence_web.history_transport import HistoryRouteAdapter, HistoryTransportError, load_history_transport
from jjamtong.tools.evidence_web.server import WorkspaceServer
from jjamtong.tools.service_analysis.test_history import EXAMPLES, analysis_bytes


class HistoryTransportTest(unittest.TestCase):
    def test_dup_capability_failure_is_fixed_code_and_closes_manifest_parent(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, _ = self._manifest(Path(directory))
            original_close = os.close
            with patch("jjamtong.tools.evidence_web.history_transport.os.dup", side_effect=NotImplementedError("DUP_CAPABILITY_CANARY")), \
                    patch("jjamtong.tools.evidence_web.history_transport.os.close", wraps=original_close) as closed:
                with self.assertRaisesRegex(HistoryTransportError, "^UNSUPPORTED_LOCAL_HISTORY_FILES$"):
                    load_history_transport(manifest)
                # Root/ancestor traversal and manifest opening all own FDs; no
                # input FD remains live after the duplicate operation fails.
                self.assertGreater(closed.call_count, 0)
                for called in closed.call_args_list:
                    with self.assertRaises(OSError):
                        os.fstat(called.args[0])

    def _manifest(self, root, *, extension=None, history_mutator=None):
        data = {"catalog": (EXAMPLES / "service-repository-catalog-v1.json").read_bytes(),
                "history": (EXAMPLES / "service-history-reader-v1.json").read_bytes(),
                "analysis": analysis_bytes()}
        if extension:
            value = json.loads(data["history"])
            value["builds"][0][extension] = {"nested": "sentinel-source-body"}
            data["history"] = json.dumps(value, separators=(",", ":")).encode()
        if history_mutator:
            value = json.loads(data["history"])
            history_mutator(value)
            data["history"] = json.dumps(value, separators=(",", ":")).encode()
        refs = {}
        for name, raw in data.items():
            path = root / "nested" / (name + ".input")
            path.parent.mkdir(exist_ok=True); path.write_bytes(raw)
            refs[name] = {"path": "nested/" + path.name, "snapshotId": {"catalog": "catalog-layout-a", "history": "history-a", "analysis": "analysis-a"}[name], "sha256": hashlib.sha256(raw).hexdigest()}
        manifest = {"schema": "jjamtong.local-history-http-manifest.v1", "scope": {"tenantId": "tenant-alpha", "authorizationContextRef": "host-local-scope-a"}, "snapshots": refs}
        path = root / "chosen.manifest.json"; path.write_text(json.dumps(manifest))
        return path, manifest

    def _request(self, server, path):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        connection.request("GET", path, headers={"Host": "127.0.0.1:" + str(server.server_port), "Origin": "http://127.0.0.1:" + str(server.server_port)})
        response = connection.getresponse(); body = json.loads(response.read()); connection.close()
        return response.status, body

    def _query(self, manifest, **optional):
        snapshots = manifest["snapshots"]
        fields = {
            "authorizationContextRef": "host-local-scope-a",
            "catalogSnapshot.snapshotId": "catalog-layout-a",
            "catalogSnapshot.digestSha256": snapshots["catalog"]["sha256"],
            "catalogSnapshot.tenantId": "tenant-alpha",
            "historySnapshot.snapshotId": "history-a",
            "historySnapshot.digestSha256": snapshots["history"]["sha256"],
            "historySnapshot.tenantId": "tenant-alpha",
            "analysisSnapshot.snapshotId": "analysis-a",
            "analysisSnapshot.digestSha256": snapshots["analysis"]["sha256"],
            "analysisSnapshot.tenantId": "tenant-alpha",
        }
        fields.update(optional)
        return "&".join(key + "=" + value for key, value in fields.items())

    def _transport_subprocess(self, manifest):
        return subprocess.run(
            [sys.executable, "-m", "jjamtong.tools.evidence_web.history_main", "--manifest", str(manifest), "--port", "1"],
            cwd=Path.cwd(), capture_output=True, text=True, timeout=2,
        )

    def test_real_http_uses_exact_manifest_identities_and_strict_wire_grammar(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, value = self._manifest(Path(directory))
            boundary = load_history_transport(manifest)
            with WorkspaceServer(None, 0, assets={}, routes={}, history_hook=HistoryRouteAdapter(boundary)) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                query = "authorizationContextRef=host-local-scope-a&catalogSnapshot.snapshotId=catalog-layout-a&catalogSnapshot.digestSha256={c}&catalogSnapshot.tenantId=tenant-alpha&historySnapshot.snapshotId=history-a&historySnapshot.digestSha256={h}&historySnapshot.tenantId=tenant-alpha&analysisSnapshot.snapshotId=analysis-a&analysisSnapshot.digestSha256={a}&analysisSnapshot.tenantId=tenant-alpha&pageSize=1&filter=%7B%7D".format(c=value["snapshots"]["catalog"]["sha256"], h=value["snapshots"]["history"]["sha256"], a=value["snapshots"]["analysis"]["sha256"])
                status, body = self._request(server, "/api/history/changes/change-commit-only/builds?" + query)
                self.assertEqual(200, status); self.assertEqual("TRUNCATED", body["status"]["state"])
                self.assertEqual("catalog-layout-a", body["selection"]["catalogSnapshot"]["snapshotId"])
                status, analyses = self._request(server, "/api/history/builds/build-jar-a/analyses?" + query)
                self.assertEqual(200, status); self.assertEqual(["analysis-a"], [item["analysisRunId"] for item in analyses["items"]])
                status, trace = self._request(server, "/api/history/traces/trace-wrong-parent?" + query)
                self.assertEqual(200, status); self.assertEqual("UNRESOLVED", trace["status"]["state"])
                status, source = self._request(server, "/api/history/builds/build-source-only/analyses?" + query)
                self.assertEqual(200, status); self.assertEqual("NOT_COLLECTED", source["status"]["state"])
                cursor = body["page"]["nextCursor"]
                status, second = self._request(server, "/api/history/changes/change-commit-only/builds?" + query + "&cursor=" + cursor)
                self.assertEqual(200, status); self.assertEqual(["build-jar-b"], [item["buildId"] for item in second["items"]])
                status, bad = self._request(server, "/api/history/changes/change-commit-only/builds?" + query + "&unknown=x")
                self.assertEqual(400, status); self.assertEqual("INVALID_HISTORY_TRANSPORT", bad["error"])
                status, missing = self._request(server, "/api/history/changes/../builds?" + query)
                self.assertEqual(400, status); self.assertEqual("INVALID_HISTORY_TRANSPORT", missing["error"])
                server.shutdown(); thread.join()

    def test_extensions_are_rejected_before_listener_construction(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, _ = self._manifest(Path(directory), extension="sourceBody")
            with self.assertRaisesRegex(HistoryTransportError, "UNSUPPORTED_HISTORY_HTTP_RECORD"):
                load_history_transport(manifest)

    def test_rejects_manifest_symlink_and_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            root = Path(directory); manifest, _ = self._manifest(root)
            duplicate = root / "duplicate.json"
            duplicate.write_text('{"schema":"x","schema":"x"}')
            with self.assertRaises(HistoryTransportError): load_history_transport(duplicate)
            link = root / "link.json"; link.symlink_to(manifest)
            with self.assertRaises(HistoryTransportError): load_history_transport(link)

    def test_fifo_manifest_and_snapshot_fail_closed_without_blocking(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            root = Path(directory)
            manifest_fifo = root / "manifest.fifo"
            os.mkfifo(manifest_fifo)
            manifest_result = self._transport_subprocess(manifest_fifo)
            self.assertNotEqual(0, manifest_result.returncode)
            self.assertEqual("INVALID_HISTORY_HTTP_FILE\n", manifest_result.stderr)

            manifest, value = self._manifest(root)
            snapshot_fifo = root / value["snapshots"]["history"]["path"]
            snapshot_fifo.unlink(); os.mkfifo(snapshot_fifo)
            snapshot_result = self._transport_subprocess(manifest)
            self.assertNotEqual(0, snapshot_result.returncode)
            self.assertEqual("INVALID_HISTORY_HTTP_FILE\n", snapshot_result.stderr)

    def test_real_http_controls_deep_filter_and_signed_page_size_grammar(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, value = self._manifest(Path(directory))
            boundary = load_history_transport(manifest)
            with WorkspaceServer(None, 0, assets={}, routes={}, history_hook=HistoryRouteAdapter(boundary)) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                base = self._query(value, filter="%7B%7D")
                deep = '{"filterSentinel":' + ("[" * 1000) + ("]" * 1000) + "}"
                status, rejected = self._request(server, "/api/history/traces/trace-good?" + self._query(value, filter=deep))
                self.assertEqual(400, status); self.assertEqual("INVALID_HISTORY_TRANSPORT", rejected["error"])
                self.assertNotIn("filterSentinel", json.dumps(rejected))
                status, valid = self._request(server, "/api/history/traces/trace-good?" + base)
                self.assertEqual(200, status); self.assertEqual("AVAILABLE", valid["status"]["state"])
                for page_size in ("-1", "0", "101"):
                    with self.subTest(page_size=page_size):
                        status, response = self._request(server, "/api/history/traces/trace-good?" + self._query(value, filter="%7B%7D", pageSize=page_size))
                        self.assertEqual(200, status)
                        self.assertEqual("INVALID_HISTORY_QUERY", response["status"]["reasons"][0])
                for page_size in ("1.0", "+1", "01", "-0", "1e2"):
                    with self.subTest(page_size=page_size):
                        status, response = self._request(server, "/api/history/traces/trace-good?" + self._query(value, filter="%7B%7D", pageSize=page_size))
                        self.assertEqual(400, status); self.assertEqual("INVALID_HISTORY_TRANSPORT", response["error"])
                server.shutdown(); thread.join()

    def test_raw_non_ascii_query_is_rejected_before_unquote(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, value = self._manifest(Path(directory))
            adapter = HistoryRouteAdapter(load_history_transport(manifest))
            status, body = adapter("/api/history/traces/trace-good?" + self._query(value, filter="{}") + "&cursor=é")
            self.assertEqual(400, status); self.assertEqual("INVALID_HISTORY_TRANSPORT", body["error"])
            status, body = adapter("/api/history/traces/trace-good?" + self._query(value, filter="{}") + "&cursor=%C3%A9")
            self.assertEqual(200, status); self.assertEqual("CURSOR_SCOPE_MISMATCH", body["status"]["reasons"][0])

    def test_cli_hides_constructor_and_listener_bind_errors(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, value = self._manifest(Path(directory))
            value["snapshots"]["catalog"]["sha256"] = "0" * 64
            manifest.write_text(json.dumps(value))
            invalid = subprocess.run(
                [sys.executable, "-m", "jjamtong.tools.evidence_web.history_main", "--manifest", str(manifest), "--port", "28741"],
                cwd=Path.cwd(), capture_output=True, text=True, timeout=2,
            )
            self.assertEqual(2, invalid.returncode)
            self.assertEqual("INVALID_HISTORY_HTTP_CONFIGURATION\n", invalid.stderr)
            self.assertNotIn(str(manifest), invalid.stderr); self.assertNotIn("Traceback", invalid.stderr)

            valid_manifest, _ = self._manifest(Path(directory))
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
                occupied.bind(("127.0.0.1", 0)); port = occupied.getsockname()[1]
                occupied.listen()
                bind = subprocess.run(
                    [sys.executable, "-m", "jjamtong.tools.evidence_web.history_main", "--manifest", str(valid_manifest), "--port", str(port)],
                    cwd=Path.cwd(), capture_output=True, text=True, timeout=2,
                )
            self.assertEqual(2, bind.returncode)
            self.assertEqual("LOCAL_HISTORY_LISTENER_UNAVAILABLE\n", bind.stderr)
            self.assertNotIn("Traceback", bind.stderr)

    def test_invalid_digest_value_types_are_contained_at_transport_and_cli_boundaries(self):
        mutations = (
            ("artifact", lambda value: value["builds"][0]["artifacts"][0].__setitem__("sha256", [])),
            ("trace", lambda value: value["traces"][0].__setitem__("indexSha256", {})),
        )
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            for label, mutate in mutations:
                with self.subTest(label=label):
                    manifest, _ = self._manifest(Path(directory), history_mutator=mutate)
                    with self.assertRaisesRegex(HistoryTransportError, "INVALID_HISTORY_HTTP_CONFIGURATION"):
                        load_history_transport(manifest)
                    process = self._transport_subprocess(manifest)
                    self.assertEqual(2, process.returncode)
                    self.assertEqual("INVALID_HISTORY_HTTP_CONFIGURATION\n", process.stderr)
                    self.assertNotIn("Traceback", process.stderr)
                    self.assertNotIn(str(manifest), process.stderr)
                    self.assertNotIn("host-local-scope-a", process.stderr)

    def test_capability_errors_from_open_and_stat_fail_closed_and_close_descriptors(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, _ = self._manifest(Path(directory))
            original_open = os.open

            def unsupported_open(name, *args, **kwargs):
                if name == manifest.name:
                    raise NotImplementedError("unsupported")
                return original_open(name, *args, **kwargs)

            with patch("jjamtong.tools.evidence_web.history_transport.os.open", side_effect=unsupported_open):
                with self.assertRaisesRegex(HistoryTransportError, "UNSUPPORTED_LOCAL_HISTORY_FILES"):
                    load_history_transport(manifest)

            original_stat = os.stat
            original_close = os.close
            closed = []

            def unsupported_stat(name, *args, **kwargs):
                if name == manifest.name:
                    raise NotImplementedError("unsupported")
                return original_stat(name, *args, **kwargs)

            def tracking_close(fd):
                closed.append(fd)
                return original_close(fd)

            with patch("jjamtong.tools.evidence_web.history_transport.os.stat", side_effect=unsupported_stat), \
                 patch("jjamtong.tools.evidence_web.history_transport.os.close", side_effect=tracking_close):
                with self.assertRaisesRegex(HistoryTransportError, "UNSUPPORTED_LOCAL_HISTORY_FILES"):
                    load_history_transport(manifest)
            self.assertGreaterEqual(len(closed), 2)

    def test_file_budgets_and_path_boundaries_fail_closed(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            root = Path(directory)
            oversized_manifest = root / "oversized.manifest"
            oversized_manifest.write_bytes(b"x" * 65_537)
            with self.assertRaisesRegex(HistoryTransportError, "INVALID_HISTORY_HTTP_FILE"):
                load_history_transport(oversized_manifest)

            manifest, value = self._manifest(root)
            history = root / value["snapshots"]["history"]["path"]
            history.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
            with self.assertRaisesRegex(HistoryTransportError, "INVALID_HISTORY_HTTP_FILE"):
                load_history_transport(manifest)

            manifest, value = self._manifest(root)
            value["snapshots"]["history"]["path"] = "nested"
            manifest.write_text(json.dumps(value))
            with self.assertRaisesRegex(HistoryTransportError, "INVALID_HISTORY_HTTP_FILE"):
                load_history_transport(manifest)

            manifest, value = self._manifest(root)
            middle = root / "middle"
            middle.symlink_to(root / "nested", target_is_directory=True)
            value["snapshots"]["history"]["path"] = "middle/history.input"
            manifest.write_text(json.dumps(value))
            with self.assertRaisesRegex(HistoryTransportError, "UNSUPPORTED_LOCAL_HISTORY_FILES"):
                load_history_transport(manifest)

            manifest, value = self._manifest(root)
            value["snapshots"]["history"]["path"] = "../history.input"
            manifest.write_text(json.dumps(value))
            with self.assertRaisesRegex(HistoryTransportError, "INVALID_HISTORY_HTTP_MANIFEST"):
                load_history_transport(manifest)

    def test_http_rejects_scope_snapshot_and_percent_query_errors(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            manifest, value = self._manifest(Path(directory))
            boundary = load_history_transport(manifest)
            with WorkspaceServer(None, 0, assets={}, routes={}, history_hook=HistoryRouteAdapter(boundary)) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                path = "/api/history/traces/trace-good?"
                base = self._query(value, filter="%7B%7D")
                for changed, expected in (("authorizationContextRef=other-scope", "AUTHORIZATION_RESTRICTED"),
                                          ("historySnapshot.snapshotId=other-history", "INVALID_HISTORY_QUERY")):
                    with self.subTest(changed=changed):
                        key, replacement = changed.split("=", 1)
                        query = base.replace(key + "=" + ("host-local-scope-a" if key == "authorizationContextRef" else "history-a"), key + "=" + replacement)
                        status, body = self._request(server, path + query)
                        self.assertEqual(200, status)
                        self.assertEqual(expected, body["status"]["reasons"][0])
                for suffix in ("&cursor=%ZZ", "&cursor=%FF", "&unknown=x", "&cursor=x&cursor=y"):
                    with self.subTest(suffix=suffix):
                        status, body = self._request(server, path + base + suffix)
                        self.assertEqual(400, status)
                        self.assertEqual("INVALID_HISTORY_TRANSPORT", body["error"])
                encoded = base.replace("catalogSnapshot.snapshotId=", "catalogSnapshot%2EsnapshotId=")
                status, encoded_body = self._request(server, path + encoded)
                self.assertEqual(200, status)
                self.assertEqual("AVAILABLE", encoded_body["status"]["state"])
                status, duplicate = self._request(server, path + encoded + "&catalogSnapshot.snapshotId=catalog-layout-a")
                self.assertEqual(400, status)
                self.assertEqual("INVALID_HISTORY_TRANSPORT", duplicate["error"])
                status, double_encoded = self._request(server, path + encoded.replace("%2E", "%252E"))
                self.assertEqual(400, status)
                self.assertEqual("INVALID_HISTORY_TRANSPORT", double_encoded["error"])
                server.shutdown(); thread.join()
