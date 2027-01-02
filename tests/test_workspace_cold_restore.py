"""Run restore CLI and public API checks from the repository root using Python stdlib.

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p test_workspace_cold_restore.py -v
    JJAMTONG_REQUIRE_WORKSPACE_RESTORE_HTTP=1 PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p test_workspace_cold_restore.py -v

The second command requires actual loopback HTTP and fresh listener processes,
including a restart from a deeply nested publication. Run as an unprivileged
user to exercise umask 0400. On macOS, both commands exercise actual inherited
read denial and post-publication cleanup denial using ACLs.
Both commands use temporary synthetic publications and no database. They move
the publication directory at the link boundary and check that a retry detects
a symlink replacement at the original path.
"""
from contextlib import contextmanager, redirect_stdout
import errno
import hashlib
import http.client
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from experiments.workspace_cold_restore.prepare_snapshots import prepare
from jjamtong.tools.evidence_web.server import Handler, QUERY_CONTRACT_HEADER
from jjamtong.tools.service_analysis import __main__ as service_cli, workspace_restore
from jjamtong.tools.service_analysis.live import MAX_INPUT_BYTES, MAX_POINTER_BYTES, SCHEMA


SERVICE = "jjamtong.tools.service_analysis"
RESTORE = SERVICE + ".workspace_restore"
DESTINATION = "recovery.json"
REPO = Path(__file__).resolve().parents[1]
CASES = (
    ("harbor", ("POST", "/arrivals", "arrive", {("arrive", "record")}),
     ("POST", "/arrivals", "dock", {("dock", "reserve")})),
    ("orchard", ("GET", "/harvests", "harvest", {("harvest", "sort"), ("harvest", "weigh"),
                                                  ("sort", "store"), ("weigh", "store")}),
     ("POST", "/crop-batches", "harvest", {("harvest", "pick"), ("pick", "pack")})),
)


class _Wire:
    def __init__(self, source):
        self.source = BytesIO(source)
        self.output = BytesIO()

    def makefile(self, *_):
        return self.source

    def settimeout(self, _):
        pass

    def sendall(self, data):
        self.output.write(data)


class _MemoryServer:
    """Replace the listener while retaining CLI wiring and the HTTP protocol handler."""
    scheme, server_port = "http", 8111
    authorities = {"127.0.0.1:8111"}
    history_hook = None

    def __init__(self, workspace, _port, **settings):
        self.workspace = workspace
        for name, value in settings.items():
            setattr(self, name, value)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def serve_forever(self):
        pass

    def request(self, path):
        request = (f"GET {path} HTTP/1.0\r\nHost: 127.0.0.1:{self.server_port}\r\n"
                   f"{QUERY_CONTRACT_HEADER}: {service_cli.QUERY_CONTRACT}\r\n\r\n")
        wire = _Wire(request.encode("ascii"))
        Handler(wire, ("127.0.0.1", 40000), self)
        with http.client.HTTPResponse(_Wire(wire.output.getvalue())) as response:
            response.begin()
            return _response(response)


def _response(response):
    return response.status, response.getheader(QUERY_CONTRACT_HEADER), json.loads(response.read())


def _chmod(*args):
    subprocess.run(["/bin/chmod", *args], check=True, capture_output=True, timeout=5)


class WorkspaceColdRestoreTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.install = self.root / "product-only"
        self.install.mkdir()
        (self.install / "jjamtong").symlink_to(REPO / "jjamtong", target_is_directory=True)
        self.env = dict(os.environ, PYTHONPATH=str(self.install), PYTHONDONTWRITEBYTECODE="1")
        self.env.pop("JJAMTONG_EVIDENCE_DSN", None)

    def _prepare(self, layout="harbor", *, deep=False):
        base = self.root / "experiments" / "workspace_cold_restore" / layout
        if deep:
            path_limit = os.pathconf(self.root, "PC_PATH_MAX")
            padding = os.pathconf(self.root, "PC_NAME_MAX") // 2
            # Leave room for the fixtures and a short recovery name. A name of
            # twice this padding still fits in a single directory component.
            remaining = path_limit - padding - len(os.fsencode(base))
            while remaining > 1:
                part_length = min(remaining - 1, padding)
                base /= "n" * part_length
                remaining -= part_length + 1
        return base, prepare(base, layout)

    def _assert_path_too_long(self, base, name):
        with self.assertRaises(OSError) as failure:
            (base / name).lstat()
        self.assertEqual(failure.exception.errno, errno.ENAMETOOLONG)
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaises(FileNotFoundError):
                os.stat(name, dir_fd=fd)
        finally:
            os.close(fd)

    def _restore_command(self, base, info, **changes):
        options = {"publication-dir": str(base), "approved-pointer": info["approvedPointer"],
                   "approved-sha256": info["approvedSha256"], "destination": DESTINATION}
        options.update(changes)
        args = [part for flag, value in options.items() if value is not None for part in ("--" + flag, value)]
        return [sys.executable, "-m", RESTORE, *args]

    def _restore(self, base, info, *, status="RESTORED", reason=None, umask=-1, **changes):
        proc = subprocess.run(self._restore_command(base, info, **changes), cwd=self.install, env=self.env,
                              capture_output=True, text=True, timeout=12, umask=umask)
        self.assertEqual(proc.stderr, "")
        self.assertNotIn(str(self.root), proc.stdout)
        self.assertNotIn("syntheticPrivateMarker", proc.stdout)
        body = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0 if status == "RESTORED" else 1, body)
        self.assertEqual(body["status"], status)
        if reason is not None:
            self.assertEqual(body, {"status": status, "reason": reason})
        return body

    def _save_approval(self, base, info, change):
        backup = base / info["approvedPointer"]
        value = json.loads(backup.read_bytes())
        change(value)
        raw = json.dumps(value).encode()
        backup.write_bytes(raw)
        return dict(info, approvedSha256=hashlib.sha256(raw).hexdigest())

    @contextmanager
    def _memory_service(self, pointer):
        instances = []

        def start(*args, **kwargs):
            server = _MemoryServer(*args, **kwargs)
            instances.append(server)
            return server

        with patch.object(service_cli, "WorkspaceServer", start), patch.object(
                sys, "argv", [SERVICE, "--workspace-pointer", str(pointer), "--port", "0"]), patch.dict(
                os.environ, {}, clear=True), redirect_stdout(StringIO()):
            service_cli.main()
        yield instances[0].request

    @contextmanager
    def _http_service(self, pointer):
        command = [sys.executable, "-m", SERVICE, "--workspace-pointer", str(pointer), "--port", "0"]
        with subprocess.Popen(command, cwd=self.install, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as proc:
            ready = Queue()
            prefix = "Source analysis: http://127.0.0.1:"

            def read_startup():
                messages = []
                for line in proc.stdout:
                    if line.startswith(prefix):
                        ready.put(line.strip())
                        return
                    messages.append(line)
                ready.put("".join(messages))

            reader = threading.Thread(target=read_startup, daemon=True)
            reader.start()
            try:
                line = ready.get(timeout=10)
                self.assertTrue(line.startswith(prefix), line)
                port = urlsplit(line.removeprefix("Source analysis: ")).port

                def request(path):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        connection.request("GET", path, headers={QUERY_CONTRACT_HEADER: service_cli.QUERY_CONTRACT})
                        with connection.getresponse() as response:
                            return _response(response)
                    finally:
                        connection.close()

                yield request
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                reader.join(timeout=5)

    def _assert_cold_restore(self, start):
        for layout, current, baseline in CASES:
            with self.subTest(layout=layout):
                base, info = self._prepare(layout, deep=layout == "orchard")
                active = base / info["activePointer"]
                with start(active) as old:
                    status, contract, body = old("/api/service/pipeline-status")
                    self.assertEqual((status, contract, body["status"], body["generation"]),
                                     (200, service_cli.QUERY_CONTRACT, "CURRENT", info["generation"]))
                    broken = b'{"syntheticPrivateMarker":'
                    active.write_bytes(broken)
                    self.assertEqual(old("/api/service/pipeline-status")[2]["status"], "STALE")

                failed_start = subprocess.run([sys.executable, "-m", SERVICE, "--workspace-pointer", str(active),
                                               "--port", "0"], cwd=self.install, env=self.env,
                                              capture_output=True, text=True, timeout=12)
                self.assertEqual(failed_start.returncode, 1)
                self.assertEqual(failed_start.stdout, "")
                self.assertIn("No valid workspace generation available", failed_start.stderr)
                self.assertNotIn(str(active), failed_start.stderr)
                self.assertNotIn("syntheticPrivateMarker", failed_start.stderr)

                # The same long leaf works in the shallow publication.
                destination_name = "x" * os.pathconf(base, "PC_NAME_MAX")
                if layout == "orchard":
                    files = set(base.iterdir())
                    self._assert_path_too_long(base, destination_name)
                    self._restore(base, info, status="FAILED", reason="PUBLICATION_FAILED",
                                  destination=destination_name)
                    self.assertEqual(set(base.iterdir()), files)
                    destination_name = DESTINATION

                receipt = self._restore(base, info, destination=destination_name)
                self.assertEqual(set(receipt), {"status", "sourceGeneration", "recoveryGeneration",
                                               "approvedPointerSha256", "inputSha256"})
                destination = base / destination_name
                first_inode = destination.stat().st_ino
                self.assertEqual(self._restore(base, info, destination=destination_name), receipt)
                self.assertEqual(destination.stat().st_ino, first_inode)
                self.assertEqual(active.read_bytes(), broken)
                saved = (base / info["approvedPointer"]).read_bytes()
                approved = json.loads(saved)
                generation = receipt["recoveryGeneration"]
                self.assertNotEqual(generation, info["generation"])
                self.assertEqual(receipt["sourceGeneration"], info["generation"])
                self.assertEqual(receipt["approvedPointerSha256"], hashlib.sha256(saved).hexdigest())
                self.assertEqual(json.loads(destination.read_bytes()), dict(approved, generation=generation))
                approved_inputs = {key: (base / approved[key]["path"]).read_bytes() for key in ("current", "baseline")}
                self.assertEqual(receipt["inputSha256"], {
                    key: hashlib.sha256(raw).hexdigest() for key, raw in approved_inputs.items()})

                with start(destination) as read:
                    self.assertEqual(read("/api/service/pipeline-status")[2],
                                     {"generation": generation, "status": "CURRENT", "reasons": []})

                    def query(endpoint, **fields):
                        path = f"/api/service/{endpoint}?" + urlencode({"workspace_generation": generation, **fields})
                        code, contract, payload = read(path)
                        self.assertEqual((code, contract, payload.get("workspaceGeneration")),
                                         (200, service_cli.QUERY_CONTRACT, generation), payload)
                        return payload

                    summary = query("summary")
                    comparison = summary["comparison"]
                    self.assertEqual(comparison["availability"], "PARTIAL")
                    self.assertEqual(summary["metrics"]["failedFiles"], 1)
                    self.assertNotEqual(comparison["current"]["revision"], comparison["baseline"]["revision"])
                    for version, (verb, route, handler, expected) in (("current", current), ("baseline", baseline)):
                        identity = json.loads(approved_inputs[version])["service"]
                        endpoints = query("endpoints", version=version)
                        expected_routes = [(verb, route, handler, version)]
                        if version == "current" and current[:2] != baseline[:2]:
                            # The current comparison also lists baseline-only APIs with their original version.
                            expected_routes.append((*baseline[:3], "baseline"))
                        self.assertEqual(endpoints["snapshotVersion"], version)
                        self.assertEqual([(item["httpMethod"], item["path"], item["handlerId"], item["snapshotVersion"])
                                          for item in endpoints["items"]], expected_routes)
                        graph = query("graph", version=version, method_id=handler)
                        self.assertEqual(graph["snapshotVersion"], version)
                        self.assertEqual({(edge["source"], edge["target"]) for edge in graph["edges"]}, expected)
                        self.assertEqual({method["id"] for method in graph["methods"]},
                                         {mid for pair in expected for mid in pair})
                        for key in ("revision", "sourceSha256"):
                            self.assertEqual(comparison[version][key], identity[key])
                            self.assertEqual(graph["snapshotIdentity"][key], identity[key])
                        partial = version == "current"
                        self.assertEqual(graph["status"], "PARTIAL" if partial else "STATIC_CANDIDATES")
                        self.assertEqual([(item["resolution"], item["resolutionReason"]) for item in graph["boundaries"]],
                                         [("UNRESOLVED", "UNRESOLVED_SYMBOL")] if partial else [])
                    for endpoint, fields in (("endpoints", {}), ("graph", {"method_id": current[2]})):
                        stale = urlencode({"workspace_generation": info["generation"], **fields})
                        code, contract, body = read(f"/api/service/{endpoint}?{stale}")
                        self.assertEqual((code, contract, body["error"]),
                                         (409, service_cli.QUERY_CONTRACT, "VERSION_MISMATCH"))

    def test_public_handler_after_cold_restore(self):
        self._assert_cold_restore(self._memory_service)

    @unittest.skipUnless(os.environ.get("JJAMTONG_REQUIRE_WORKSPACE_RESTORE_HTTP") == "1",
                         "set JJAMTONG_REQUIRE_WORKSPACE_RESTORE_HTTP=1 to require real loopback")
    def test_public_http_after_process_restart(self):
        self._assert_cold_restore(self._http_service)

    def test_rejects_missing_selection_digest_and_unsupported_pointer(self):
        base, info = self._prepare()
        saved = base / info["approvedPointer"]
        original = saved.read_bytes()
        for field in ("publication-dir", "approved-pointer", "approved-sha256", "destination"):
            with self.subTest(field=field):
                self._restore(base, info, status="UNKNOWN", reason="RECOVERY_SELECTION_REQUIRED", **{field: None})
        self._restore(base, info, status="FAILED", reason="APPROVAL_DIGEST_MISMATCH", **{"approved-sha256": "f" * 64})
        for key, value in (("runtime", {"path": "../runtime.json", "sha256": "0" * 64}),
                           ("evidenceInputs", {"config": "syntheticPrivateMarker", "dependencies": []})):
            saved.write_bytes(original)
            changed = self._save_approval(base, info, lambda pointer: pointer.update({key: value}))
            self._restore(base, changed, status="UNSUPPORTED", reason="SOURCE_ONLY_V2_REQUIRED")
        saved.write_bytes(original)

        def v1(value):
            value.update(schema=SCHEMA)
            value.pop("evidenceInputs")

        changed = self._save_approval(base, info, v1)
        self._restore(base, changed, status="UNSUPPORTED", reason="SOURCE_ONLY_V2_REQUIRED")
        self.assertFalse((base / DESTINATION).exists())

    def test_cli_argument_errors_do_not_echo_operator_paths(self):
        private_path = self.root / "syntheticPrivateMarker"
        proc = subprocess.run([sys.executable, "-m", RESTORE, "--incorrect-option", str(private_path)],
                              cwd=self.install, env=self.env, capture_output=True, text=True, timeout=12)
        self.assertEqual((proc.returncode, proc.stderr), (2, ""))
        self.assertEqual(json.loads(proc.stdout), {"status": "FAILED", "reason": "INVALID_ARGUMENTS"})

    def test_lost_cli_response_returns_same_publication_on_retry(self):
        base, info = self._prepare("orchard")
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        with os.fdopen(write_fd, "wb") as disconnected:
            proc = subprocess.run(self._restore_command(base, info), cwd=self.install, env=self.env,
                                  stdout=disconnected, stderr=subprocess.PIPE, text=True, timeout=12)
        self.assertEqual((proc.returncode, proc.stderr), (1, ""))

        destination = base / DESTINATION
        published = json.loads(destination.read_bytes())
        inode = destination.stat().st_ino
        receipt = self._restore(base, info)
        self.assertEqual(receipt["recoveryGeneration"], published["generation"])
        self.assertEqual(receipt["approvedPointerSha256"], info["approvedSha256"])
        self.assertEqual(destination.stat().st_ino, inode)
        (base / published["current"]["path"]).unlink()
        self._restore(base, info, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        self.assertEqual(destination.stat().st_ino, inode)

    def test_declared_bytes_and_budgets_fail_closed(self):
        base, info = self._prepare("orchard")
        saved = base / info["approvedPointer"]
        pointer_bytes = saved.read_bytes()
        pointer = json.loads(pointer_bytes)
        current = base / pointer["current"]["path"]
        baseline = base / pointer["baseline"]["path"]
        original_baseline = baseline.read_bytes()
        baseline.write_bytes(b"syntheticPrivateMarker")
        self._restore(base, info, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        changed = self._save_approval(base, info, lambda value: value["baseline"].update(
            sha256=hashlib.sha256(b"syntheticPrivateMarker").hexdigest()))
        self._restore(base, changed, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        saved.write_bytes(pointer_bytes)
        baseline.unlink()
        self._restore(base, info, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        baseline.write_bytes(original_baseline)
        with current.open("r+b") as stream:
            stream.truncate(MAX_INPUT_BYTES + 1)
        self._restore(base, info, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        with saved.open("r+b") as stream:
            stream.truncate(MAX_POINTER_BYTES + 1)
        self._restore(base, info, status="FAILED", reason="APPROVED_POINTER_UNREADABLE")
        self.assertFalse((base / DESTINATION).exists())

    def test_declared_input_must_be_readable_by_absolute_path(self):
        base, info = self._prepare(deep=True)
        name = "x" * os.pathconf(base, "PC_NAME_MAX")
        self._assert_path_too_long(base, name)
        approved = json.loads((base / info["approvedPointer"]).read_bytes())
        source = approved["current"]["path"]
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        try:
            # The exact approved bytes still exist and are readable via dir_fd.
            os.rename(source, name, src_dir_fd=fd, dst_dir_fd=fd)
            try:
                changed = self._save_approval(base, info, lambda value: value["current"].update(path=name))
                self._restore(base, changed, status="FAILED", reason="DECLARED_INPUT_REJECTED")
                self.assertFalse((base / DESTINATION).exists())
            finally:
                os.rename(name, source, src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            os.close(fd)

    def test_scope_rejects_traversal_symlinks_and_nonregular_files(self):
        base, info = self._prepare()
        backup = base / info["approvedPointer"]
        pointer_bytes = backup.read_bytes()
        source = base / json.loads(pointer_bytes)["current"]["path"]
        original_source = source.read_bytes()
        outside = base.parent / "outside.json"
        source.rename(outside)
        for reference in ("../outside.json", str(outside), "now.json\x00suffix"):
            changed = self._save_approval(base, info, lambda value: value["current"].update(path=reference))
            self._restore(base, changed, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        backup.write_bytes(pointer_bytes)
        source.symlink_to(outside)
        self._restore(base, info, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        source.unlink()
        os.mkfifo(source)
        self._restore(base, info, status="FAILED", reason="DECLARED_INPUT_REJECTED")
        source.unlink()
        outside.rename(source)
        (base / "alias").symlink_to(backup.parent, target_is_directory=True)
        self._restore(base, info, status="FAILED", reason="APPROVED_POINTER_UNREADABLE",
                      **{"approved-pointer": "alias/" + backup.name})
        self._restore(base, info, status="FAILED", reason="INVALID_RECOVERY_SELECTION", destination="../outside.json")
        self._restore(base, info, status="FAILED", reason="INVALID_RECOVERY_SELECTION", destination="nested/new.json")
        self._restore(base, info, status="FAILED", reason="DESTINATION_CONFLICT", destination=source.name)
        self.assertEqual(source.read_bytes(), original_source)
        ambiguous = Path("//" + str(base).lstrip("/"))
        self._restore(ambiguous, info, status="FAILED", reason="INVALID_RECOVERY_SELECTION")
        aliased_base = self.root / "aliased-publication"
        aliased_base.symlink_to(base, target_is_directory=True)
        self._restore(aliased_base, info, status="FAILED", reason="PUBLICATION_DIRECTORY_UNAVAILABLE")
        self.assertFalse((base / DESTINATION).exists())

    @unittest.skipIf(os.geteuid() == 0, "root bypasses POSIX permission bits")
    def test_actual_read_and_write_denial(self):
        base, info = self._prepare()
        approved = base / info["approvedPointer"]
        current = base / json.loads(approved.read_bytes())["current"]["path"]
        for path, reason in ((approved, "APPROVED_POINTER_UNREADABLE"), (current, "DECLARED_INPUT_REJECTED"),
                             (base, "PUBLICATION_FAILED")):
            mode = path.stat().st_mode & 0o777
            try:
                path.chmod(0o500 if path == base else 0)
                self._restore(base, info, status="FAILED", reason=reason)
                self.assertFalse((base / DESTINATION).exists())
            finally:
                path.chmod(mode)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses POSIX permission bits")
    def test_public_cli_rejects_pointer_unreadable_under_umask(self):
        for layout, _, _ in CASES:
            with self.subTest(layout=layout):
                base, info = self._prepare(layout)
                files = set(base.iterdir())
                self._restore(base, info, status="FAILED", reason="PUBLICATION_FAILED", umask=0o400)
                self.assertEqual(set(base.iterdir()), files)
                receipt = self._restore(base, info, umask=0o077)
                self.assertEqual(self._restore(base, info, umask=0o400), receipt)

    @unittest.skipUnless(sys.platform == "darwin" and os.geteuid() != 0,
                         "requires macOS ACLs and an unprivileged user")
    def test_public_cli_rejects_pointer_with_inherited_read_denial(self):
        for layout, _, _ in CASES:
            with self.subTest(layout=layout):
                base, info = self._prepare(layout)
                files = set(base.iterdir())
                _chmod("+a", "everyone deny read,file_inherit,only_inherit", str(base))
                try:
                    self._restore(base, info, status="FAILED", reason="PUBLICATION_FAILED", umask=0o077)
                    self.assertEqual(set(base.iterdir()), files)
                finally:
                    _chmod("-N", str(base))
                self._restore(base, info, umask=0o077)

    @unittest.skipUnless(sys.platform == "darwin" and os.geteuid() != 0,
                         "requires macOS ACLs and an unprivileged user")
    def test_public_cli_reports_committed_pointer_when_acl_denies_cleanup(self):
        import pwd

        base, info = self._prepare("orchard")
        destination = base / DESTINATION
        files = set(base.iterdir())
        user = pwd.getpwuid(os.geteuid()).pw_name

        self.addCleanup(lambda: _chmod("-N", str(base), *(str(path) for path in set(base.iterdir()) - files)))
        _chmod("+a", f"{user} deny delete,file_inherit,only_inherit", str(base))
        _chmod("+a", f"{user} deny delete_child", str(base))

        receipt = self._restore(base, info)
        temporary, = set(base.iterdir()) - files - {destination}
        self.assertTrue(temporary.name.startswith(".workspace-restore-"))
        with self.assertRaises(PermissionError):
            temporary.unlink()
        self.assertTrue(temporary.samefile(destination))
        self.assertEqual(json.loads(destination.read_bytes())["generation"], receipt["recoveryGeneration"])
        self.assertEqual(self._restore(base, info), receipt)
        self.assertEqual(set(base.iterdir()), files | {destination, temporary})

    def test_interrupt_after_link_leaves_retryable_pointer_without_failure_receipt(self):
        base, info = self._prepare()
        stdout = StringIO()
        with patch.object(sys, "argv", self._restore_command(base, info)[2:]), redirect_stdout(stdout), patch.object(
                workspace_restore.os, "unlink", side_effect=KeyboardInterrupt):
            self.assertEqual(workspace_restore.main(), 130)
        self.assertEqual(stdout.getvalue(), "")
        destination = base / DESTINATION
        inode = destination.stat().st_ino
        receipt = self._restore(base, info)
        self.assertEqual(receipt["recoveryGeneration"], json.loads(destination.read_bytes())["generation"])
        self.assertEqual(destination.stat().st_ino, inode)

    def test_destination_conflict_and_interrupted_publication_preserve_files(self):
        base, info = self._prepare()
        destination = base / DESTINATION
        prior = b"syntheticPrivateMarker"
        destination.write_bytes(prior)
        self._restore(base, info, status="FAILED", reason="DESTINATION_CONFLICT")
        self.assertEqual(destination.read_bytes(), prior)
        destination.unlink()
        args = (base, info["approvedPointer"], info["approvedSha256"], DESTINATION)
        files = set(base.iterdir())
        with patch.object(workspace_restore.os, "fsync", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                workspace_restore.restore_workspace(*args)
        self.assertEqual(set(base.iterdir()), files)

        real_link = os.link

        def competing_link(*args, **kwargs):
            destination.write_bytes(prior)
            return real_link(*args, **kwargs)

        with patch.object(workspace_restore.os, "link", side_effect=competing_link):
            result = workspace_restore.restore_workspace(*args)
        self.assertEqual(result, {"status": "FAILED", "reason": "DESTINATION_CONFLICT"})
        self.assertEqual(set(base.iterdir()), files | {destination})
        self.assertEqual(destination.read_bytes(), prior)

    def test_publication_rejects_changed_staged_pointer_bytes(self):
        base, info = self._prepare()
        files = set(base.iterdir())
        real_fsync = os.fsync

        def change_content(fd):
            staged, = set(base.iterdir()) - files
            raw = staged.read_bytes()
            prefix = b'"generation":"restore-'
            offset = raw.index(prefix) + len(prefix)
            os.lseek(fd, offset, os.SEEK_SET)
            # A different generation is still valid JSON with the same length.
            os.write(fd, b"1" if raw[offset:offset + 1] == b"0" else b"0")
            real_fsync(fd)

        with patch.object(workspace_restore.os, "fsync", side_effect=change_content):
            result = workspace_restore.restore_workspace(base, info["approvedPointer"],
                                                         info["approvedSha256"], DESTINATION)
        self.assertEqual(result, {"status": "FAILED", "reason": "PUBLICATION_FAILED"})
        self.assertEqual(set(base.iterdir()), files)

    def test_publication_rejects_generation_changed_at_link(self):
        real_link = os.link
        for layout, _, _ in CASES:
            with self.subTest(layout=layout):
                base, info = self._prepare(layout)
                destination = base / DESTINATION
                files = set(base.iterdir())
                changed_bytes = []

                def change_generation(staged, name, **kwargs):
                    path = base / staged
                    raw = path.read_bytes()
                    prefix = b'"generation":"restore-'
                    offset = raw.index(prefix) + len(prefix)
                    replacement = b"1" if raw[offset:offset + 1] == b"0" else b"0"
                    changed = raw[:offset] + replacement + raw[offset + 1:]
                    path.write_bytes(changed)
                    changed_bytes.append(changed)
                    return real_link(staged, name, **kwargs)

                args = (base, info["approvedPointer"], info["approvedSha256"], DESTINATION)
                with patch.object(workspace_restore.os, "link", side_effect=change_generation):
                    result = workspace_restore.restore_workspace(*args)
                self.assertEqual(result, {"status": "FAILED", "reason": "PUBLICATION_FAILED"})
                self.assertEqual(set(base.iterdir()), files | {destination})
                self.assertEqual(destination.read_bytes(), changed_bytes[0])
                self._restore(base, info, status="FAILED", reason="DESTINATION_CONFLICT")
                self.assertEqual(destination.read_bytes(), changed_bytes[0])

    @unittest.skipIf(os.geteuid() == 0, "root bypasses POSIX permission bits")
    def test_publication_rejects_read_permission_revoked_at_link(self):
        real_link = os.link
        for layout, _, _ in CASES:
            with self.subTest(layout=layout):
                base, info = self._prepare(layout)
                destination = base / DESTINATION
                files = set(base.iterdir())

                def revoke_read_permission(staged, name, **kwargs):
                    (base / staged).chmod(0)
                    return real_link(staged, name, **kwargs)

                args = (base, info["approvedPointer"], info["approvedSha256"], DESTINATION)
                with patch.object(workspace_restore.os, "link", side_effect=revoke_read_permission):
                    result = workspace_restore.restore_workspace(*args)
                self.assertEqual(result, {"status": "FAILED", "reason": "PUBLICATION_FAILED"})
                self.assertEqual(set(base.iterdir()), files | {destination})
                inode = destination.stat().st_ino
                with self.assertRaises(PermissionError):
                    destination.read_bytes()
                self._restore(base, info, status="FAILED", reason="PUBLICATION_FAILED")
                destination.chmod(0o600)
                receipt = self._restore(base, info)
                self.assertEqual(json.loads(destination.read_bytes())["generation"], receipt["recoveryGeneration"])
                self.assertEqual(destination.stat().st_ino, inode)

    def test_publication_rechecks_concurrent_destination_after_cleanup(self):
        base, info = self._prepare()
        destination = base / DESTINATION
        files = set(base.iterdir())
        real_link = os.link
        real_unlink = os.unlink
        changed = b"syntheticPrivateMarker"

        def competing_link(*args, **kwargs):
            real_link(*args, **kwargs)
            return real_link(*args, **kwargs)  # An identical publication already won.

        def change_during_cleanup(temporary, **kwargs):
            real_unlink(temporary, **kwargs)
            destination.write_bytes(changed)

        args = (base, info["approvedPointer"], info["approvedSha256"], DESTINATION)
        with patch.object(workspace_restore.os, "link", side_effect=competing_link), patch.object(
                workspace_restore.os, "unlink", side_effect=change_during_cleanup):
            result = workspace_restore.restore_workspace(*args)
        self.assertEqual(result, {"status": "FAILED", "reason": "PUBLICATION_FAILED"})
        self.assertEqual(set(base.iterdir()), files | {destination})
        self.assertEqual(destination.read_bytes(), changed)

    def test_cli_rejects_replaced_publication_directory_at_link(self):
        real_link = os.link
        for layout, _, _ in CASES:
            with self.subTest(layout=layout):
                base, info = self._prepare(layout)
                moved = base.with_name(base.name + "-moved")
                files = {path.name for path in base.iterdir()}
                staged_bytes = []

                def move_at_link(staged, name, **kwargs):
                    staged_bytes.append((base / staged).read_bytes())
                    base.rename(moved)
                    base.mkdir()
                    real_link(staged, name, **kwargs)
                    if layout == "orchard":
                        # Even the same pointer inode under a different directory is insufficient.
                        real_link(moved / name, base / name)

                stdout = StringIO()
                with patch.object(workspace_restore.os, "link", side_effect=move_at_link), patch.object(
                        sys, "argv", self._restore_command(base, info)[2:]), redirect_stdout(stdout):
                    code = workspace_restore.main()

                committed = moved / DESTINATION
                self.assertEqual({path.name for path in moved.iterdir()}, files | {DESTINATION})
                self.assertEqual(committed.read_bytes(), staged_bytes[0])
                replacement = base / DESTINATION
                if layout == "orchard":
                    self.assertTrue(replacement.samefile(committed))
                else:
                    self.assertFalse(replacement.exists())
                self.assertEqual(code, 1, stdout.getvalue())
                self.assertEqual(json.loads(stdout.getvalue()), {"status": "FAILED", "reason": "PUBLICATION_FAILED"})

                # Put the approved directory back at the requested path. The link is retryable.
                base.rename(base.with_name(base.name + "-replacement"))
                moved.rename(base)
                inode = (base / DESTINATION).stat().st_ino
                receipt = self._restore(base, info)
                self.assertEqual(receipt["recoveryGeneration"], json.loads(staged_bytes[0])["generation"])
                self.assertEqual((base / DESTINATION).stat().st_ino, inode)

    def test_retry_rejects_symlink_swapped_in_after_existing_pointer_check(self):
        base, info = self._prepare()
        self._restore(base, info)
        original = (base / DESTINATION).read_bytes()
        moved = base.with_name(base.name + "-moved")
        real_publish = workspace_restore._publish

        def swap_after_publish(*args):
            real_publish(*args)
            base.rename(moved)
            base.symlink_to(moved, target_is_directory=True)

        with patch.object(workspace_restore, "_publish", side_effect=swap_after_publish):
            result = workspace_restore.restore_workspace(base, info["approvedPointer"],
                                                         info["approvedSha256"], DESTINATION)
        self.assertTrue(base.is_symlink())
        self.assertEqual((moved / DESTINATION).read_bytes(), original)
        self.assertEqual(result, {"status": "FAILED", "reason": "PUBLICATION_FAILED"})

    def test_absent_optional_baseline_stays_unconfigured(self):
        base, info = self._prepare()
        changed = self._save_approval(base, info, lambda value: value.update(baseline=None))
        receipt = self._restore(base, changed)
        self.assertIsNone(receipt["inputSha256"]["baseline"])
        with self._memory_service(base / DESTINATION) as read:
            self.assertEqual(read("/api/service/comparison")[2]["availability"], "NOT_CONFIGURED")
            self.assertEqual(read("/api/service/endpoints?version=baseline")[0], 400)
