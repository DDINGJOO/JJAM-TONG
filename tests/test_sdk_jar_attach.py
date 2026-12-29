"""Exercise the documented attach CLI and consume real SDK builds offline."""

import ctypes
import errno
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo
from zlib import crc32


if sys.platform != "win32":
    import fcntl
    import termios


ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "jjamtong/sdk/java/evidence-contract"
CLI = ROOT / "jjamtong/tools/build_inventory/sdk_artifact_receipt.py"
GUIDE = ROOT / "docs/wiki/Home.md"
CONSUMER = ROOT / "experiments/sdk_jar_attach/Consumer.java"
ATTACHED = Path("lib/evidence-contract.jar")
RELEASE = "example:local-sdk:v4"


def documented_commands():
    section = GUIDE.read_text(encoding="utf-8").split("## 승인한 Java SDK JAR 연결\n", 1)[1]
    return [block.split("```", 1)[0] for block in section.split("```sh\n")[1:]]


class AttachFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.java_home = Path(os.environ["JDK21_HOME"]).resolve(strict=True)
        temporary = tempfile.TemporaryDirectory(prefix="sdk-attach-", dir=os.environ["TMPDIR"])
        cls.addClassCleanup(temporary.cleanup)
        cls.work = Path(temporary.name).resolve()
        cls.cli = Path(shutil.copyfile(CLI, cls.work / CLI.name))
        cls.consumer = Path(shutil.copyfile(CONSUMER, cls.work / CONSUMER.name))
        for name in ("home", "tmp"):
            (cls.work / name).mkdir()
        cls.env = {
            "HOME": str(cls.work / "home"),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(cls.work / "tmp"),
        }
        if sys.platform == "win32":
            cls.env.update(SystemRoot=os.environ["SystemRoot"], TEMP=cls.env["TMPDIR"],
                           TMP=cls.env["TMPDIR"], PATH=str(Path(os.environ["SystemRoot"]) / "System32"))
        cls.approved = cls.build_sdk("producer")
        cls.alternate = cls.build_sdk("other-producer", variant=True)
        cls.approval = sha256(cls.approved).hexdigest()
        if cls.approved == cls.alternate:
            raise AssertionError("The two SDK builds must have different bytes.")

    @classmethod
    def build_sdk(cls, name, *, variant=False):
        producer = cls.work / name
        # Copy the contents without inheriting the checkout's read-only directory modes.
        for source in (SDK / "src").rglob("*"):
            if source.is_file():
                target = producer / source.relative_to(SDK)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        shutil.copyfile(SDK / "build.py", producer / "build.py")
        if variant:
            linker = next(producer.rglob("EvidenceLinker.java"))
            source = linker.read_text(encoding="utf-8")
            original = "public final class EvidenceLinker {"
            if source.count(original) != 1:
                raise AssertionError("The alternate SDK must have distinguishable class bytes.")
            linker.write_text(source.replace(original,
                              original + "\n    private static final int SYNTHETIC_BUILD_MARKER = 2;"),
                              encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-B", "build.py", "--java-home", str(cls.java_home)],
            cwd=producer, env=cls.env, capture_output=True, text=True, timeout=60,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        artifact = (producer / "build/evidence-contract.jar").read_bytes()
        report = json.loads((producer / "build/verification.json").read_text(encoding="utf-8"))
        pin = sha256(artifact).hexdigest()
        if (report["artifact_sha256"] != pin or not report["javac"].startswith("javac 21.")
                or f"JAR evidence-contract.jar SHA256 {pin}" not in result.stdout):
            raise AssertionError("Build report must bind the JDK 21 invocation to the produced JAR.")
        return artifact

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="project-", dir=self.work)
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.lib = self.project / "lib"
        self.lib.mkdir(mode=0o700)

    def attach_command(self, *, lib="lib", release=RELEASE, approved_release=RELEASE, pin=...,
                       max_bytes=None, protect=True, extra=()):
        command = [sys.executable, "-B", str(self.cli), "attach",
                   "--lib-dir", str(lib), "--release-id", release]
        if self.private:
            command.append("--private-lib")
        elif protect:
            command.append("--keep-lib-protected")
        if approved_release is not None:
            command.extend(("--approved-release-id", approved_release))
        if pin is not None:
            command.extend(("--approved-sha256", self.approval.upper() if pin is ... else pin))
        if max_bytes is not None:
            command.extend(("--max-bytes", str(max_bytes)))
        return [*command, *extra]

    def attach(self, data=None, *, stdin=None, cwd=None, umask=-1, **options):
        completed = subprocess.run(
            self.attach_command(**options), input=data, stdin=stdin,
            cwd=cwd or self.project, env=self.env, umask=umask, capture_output=True, timeout=15,
        )
        return self.parse_result(completed.returncode, completed.stdout, completed.stderr)

    def parse_result(self, returncode, stdout, stderr):
        self.assertEqual(stderr, b"", stderr.decode(errors="replace"))
        self.assertNotIn(os.fsencode(self.work), stdout)
        self.assertNotIn(b"PK\x03\x04", stdout)
        self.assertEqual(len(stdout.splitlines()), 1)
        return returncode, json.loads(stdout)

    def assert_failure(self, result, status, reason, *, code=1):
        self.assertEqual(result, (code, {"status": status, "reason": reason}))

    def assert_directory(self, lib, *entries, anchor=".keep"):
        self.assertCountEqual(list(lib.iterdir()), [lib / anchor, *entries] if anchor else entries)

    def receipt(self, lib=None, pin=None):
        return (lib or self.lib) / f".sdk-{pin or self.approval}.verified"

    def candidate(self, lib=None, pin=None):
        return self.receipt(lib, pin).with_suffix(".candidate")

    def java(self, command, *, cwd=None, exit_code=0):
        tool, *args = command
        completed = subprocess.run(
            [str(self.java_home / "bin" / tool), *map(str, args)],
            cwd=cwd or self.project, env=self.env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(completed.returncode, exit_code, completed.stderr or completed.stdout)
        if exit_code == 0:
            self.assertEqual(completed.stderr, "")
        return completed

    def check_consumers(self):
        expected = (
            "sdkStatus=UNRESOLVED\nloadedJar=lib/evidence-contract.jar\n"
            f"loadedSha256={self.approval}\n"
        )
        for layout, release, separate_module in (
            ("standalone app", RELEASE, False),
            ("dispatch/components", "local/dispatch 21", True),
        ):
            with self.subTest(layout=layout):
                project = self.project / layout
                lib = project / "lib"
                project.mkdir(mode=0o700, parents=True)
                lib.mkdir(mode=0o700)
                anchor = "retained-module" if separate_module else None
                if anchor:
                    (lib / anchor).touch()
                root_stat, lib_stat = project.stat(), lib.stat()
                if not self.private:
                    self.assertFalse((root_stat.st_flags | lib_stat.st_flags) & stat.UF_APPEND)
                options = {"cwd": project, "release": release, "approved_release": release}
                self.assertEqual(self.attach(self.approved, max_bytes=len(self.approved), **options),
                                 (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                      "releaseId": release, "sha256": self.approval}))
                self.assertTrue(os.path.samestat(project.stat(), root_stat))
                self.assertEqual(project.stat().st_ctime_ns, root_stat.st_ctime_ns)
                if not self.private:
                    self.assertEqual(project.stat().st_flags, root_stat.st_flags)
                    self.assertEqual(lib.stat().st_flags, lib_stat.st_flags | stat.UF_APPEND)
                self.assertEqual(lib.stat().st_mode, lib_stat.st_mode)
                self.assertEqual(lib.stat().st_uid, lib_stat.st_uid)
                attached = project / ATTACHED
                receipt = self.receipt(lib)
                candidate = self.candidate(lib)
                files = (attached,) if self.private else (receipt, candidate, attached)
                self.assertEqual(len({file.stat().st_ino for file in files}), len(files))
                for file in files:
                    info = file.stat()
                    if sys.platform == "win32":
                        self.assertFalse(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    else:
                        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
                    self.assertEqual(info.st_nlink, 1)
                    if not self.private:
                        self.assertTrue(info.st_flags & stat.UF_IMMUTABLE)
                    self.assertEqual(file.read_bytes(), self.approved)
                self.assert_directory(lib, *files, anchor=anchor)
                shutil.copyfile(self.consumer, project / "Consumer.java")
                javac = ["javac", "-Xlint:all", "-Werror", "-cp", ATTACHED,
                         "-d", "consumer-classes", "Consumer.java"]
                self.java(javac, cwd=project)
                main, classpath = "sample.attach.Consumer", ["consumer-classes", ATTACHED]
                if separate_module:
                    launcher = project / "Launch.java"
                    launcher.write_text(
                        "package org.dispatch; import sample.attach.Consumer; "
                        "public class Launch { public static void main(String[] args) "
                        "{ System.exit(Consumer.report(args[0])); } }\n", encoding="utf-8",
                    )
                    self.java(["jar", "--create", "--file", "module.jar", "-C",
                               "consumer-classes", "."], cwd=project)
                    self.java(["javac", "-Xlint:all", "-Werror", "-cp",
                               os.pathsep.join(("module.jar", str(ATTACHED))),
                               "-d", "launcher-classes", launcher.name], cwd=project)
                    main, classpath = "org.dispatch.Launch", ["launcher-classes", "module.jar", ATTACHED]
                run = ["java", "-cp", os.pathsep.join(map(str, classpath)), main, self.approval]
                self.assertEqual(self.java(run, cwd=project).stdout, expected)
                app_only_classpath = run.copy()
                app_only_classpath[2] = os.pathsep.join(map(str, classpath[:-1]))
                denied = self.java(app_only_classpath, cwd=project, exit_code=1)
                self.assertEqual(denied.stdout, "status=UNKNOWN reason=classpath-load-failed\n")
                self.assertEqual(denied.stderr, "")
                missing_approval = self.java([*run[:-1], ""], cwd=project, exit_code=1)
                self.assertEqual(missing_approval.stdout, "status=UNKNOWN reason=approval-unavailable\n")
                self.assertEqual(missing_approval.stderr, "")

                self.assert_failure(self.attach(self.alternate, **options), "MISMATCH", "sha256-mismatch")
                self.assert_failure(self.attach(self.approved, **options), "RESTRICTED", "output-exists")
                self.assertEqual(attached.read_bytes(), self.approved)
                self.assert_directory(lib, *files, anchor=anchor)
                self.assertEqual(self.java(run, cwd=project).stdout, expected)

                shadow = project / "shadow.jar"
                shadow.write_bytes(self.approved)
                shadow_run = run.copy()
                shadow_run[2] = shadow.name + os.pathsep + run[2]
                denied = self.java(shadow_run, cwd=project, exit_code=1)
                self.assertEqual(denied.stdout, "status=UNKNOWN reason=unexpected-code-source\n")
                self.assertEqual(denied.stderr, "")

                if not self.private:
                    with self.assertRaises(PermissionError):
                        attached.write_bytes(self.alternate)
                    os.chflags(attached, 0)  # Simulate an owner breaking the publication guard.
                attached.write_bytes(self.alternate)
                if not self.private:
                    self.assertEqual(receipt.read_bytes(), self.approved)
                denied = self.java(run, cwd=project, exit_code=1)
                self.assertEqual(denied.stdout, "status=UNKNOWN reason=sha256-mismatch\n")
                self.assertEqual(denied.stderr, "")

                if sys.platform == "win32":
                    attached.unlink()
                    reason = "jar-unavailable"
                else:
                    attached.chmod(0)
                    reason = "jar-unreadable"
                denied = self.java(run, cwd=project, exit_code=1)
                self.assertEqual(denied.stdout, f"status=UNKNOWN reason={reason}\n")
                self.assertEqual(denied.stderr, "")


@unittest.skipUnless(sys.platform == "win32", "Windows private publication")
class WindowsAttachTest(AttachFixture):
    private = True

    def test_windows_guide(self):
        section = GUIDE.read_text(encoding="utf-8").split("## 승인한 Java SDK JAR 연결\n", 1)[1]
        attach, consume = [block.split("```", 1)[0].strip() for block in section.split("```bat\n")[1:]]
        shutil.copyfile(self.cli, self.project / self.cli.name)
        shutil.copyfile(self.consumer, self.project / self.consumer.name)
        (self.project / "input.jar").write_bytes(self.approved)
        path = os.pathsep.join((str(Path(sys.executable).parent), str(self.java_home / "bin"), self.env["PATH"]))
        env = dict(self.env, PATH=path, APPROVED_SHA256=self.approval)

        def run(command):
            result = subprocess.run("cmd.exe /d /c " + command, cwd=self.project, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            return result.stdout

        self.assertEqual(json.loads(run(attach)), {
            "status": "ATTACHED", "releaseId": "sdk-v1", "path": ATTACHED.as_posix(), "sha256": self.approval,
        })
        self.assertIn("loadedSha256=" + self.approval, run(consume).splitlines())

    def test_binary_input_mode_failure_is_an_input_error(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        with patch("msvcrt.setmode", side_effect=OSError(errno.EBADF, "closed")):
            with self.assertRaises(cli._AttachFailure) as result:
                cli._read_jar(1024)
        self.assertEqual((result.exception.status, result.exception.reason), ("RESTRICTED", "input-denied"))
        self.assertEqual(list(self.lib.iterdir()), [])

    def test_write_only_input_is_denied(self):
        keep = self.lib / "existing"
        keep.write_bytes(b"keep")
        with (self.project / "write-only.jar").open("wb") as source:
            self.assert_failure(self.attach(stdin=source), "RESTRICTED", "input-denied")
        self.assertEqual(list(self.lib.iterdir()), [keep])
        self.assertEqual(keep.read_bytes(), b"keep")

    def test_denied_file_creation_preserves_existing_data(self):
        keep = self.lib / "existing"
        keep.write_bytes(b"keep")
        # Deny FILE_ADD_FILE only on this disposable test directory.
        def acl(*args):
            subprocess.run(["icacls.exe", str(self.lib), *args], check=True,
                           capture_output=True, timeout=10)

        acl("/deny", "*S-1-1-0:(WD)")
        try:
            self.assert_failure(self.attach(self.approved), "RESTRICTED", "output-denied")
            self.assertEqual(list(self.lib.iterdir()), [keep])
            self.assertEqual(keep.read_bytes(), b"keep")
        finally:
            acl("/remove:d", "*S-1-1-0")

    def test_failed_stage_deletion_and_close_remain_partial(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        native = ctypes.WinDLL("ntdll")
        real_close = kernel.CloseHandle
        real_close.argtypes = [ctypes.c_void_p]
        real_close.restype = ctypes.c_int

        def deny_write(*args):
            ctypes.set_last_error(5)
            return 0

        keep = self.lib / "existing"
        keep.write_bytes(b"keep")

        def close_with_error(handle):
            self.assertTrue(real_close(handle))
            ctypes.set_last_error(5)
            return 0

        cwd = os.getcwd()
        try:
            os.chdir(self.project)
            with patch.object(ctypes, "WinDLL", side_effect=[kernel, native]), \
                    patch.object(kernel, "WriteFile", side_effect=deny_write), \
                    patch.object(native, "NtSetInformationFile", return_value=-1) as deletion, \
                    patch.object(kernel, "CloseHandle", side_effect=close_with_error):
                with self.assertRaises(cli._AttachFailure) as result:
                    with cli._windows_lib() as publish:
                        publish(self.approved)
            self.assertEqual(deletion.call_args.args[-1], 13)
            self.assertEqual((result.exception.status, result.exception.reason),
                             ("PARTIAL", "output-denied-stage-unconfirmed"))
            self.assertEqual(keep.read_bytes(), b"keep")
            stage, = set(self.lib.iterdir()) - {keep}
            self.assertRegex(stage.name, r"^\.sdk-[0-9a-f]{32}\.tmp$")
        finally:
            os.chdir(cwd)

    def test_directory_close_preserves_primary_failure(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        keep = self.lib / "existing"
        keep.write_bytes(b"keep")
        cwd = os.getcwd()
        try:
            os.chdir(self.project)
            for reason in ("input-denied", "output-denied"):
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                native = ctypes.WinDLL("ntdll")
                close = kernel.CloseHandle
                close.argtypes = [ctypes.c_void_p]
                close.restype = ctypes.c_int
                closed = []

                def fail_directory_close(handle):
                    self.assertTrue(close(handle))
                    closed.append(handle)
                    # On write denial the stage closes before the directory handles.
                    return int(reason == "output-denied" and len(closed) == 1)

                def deny_write(*args):
                    ctypes.set_last_error(5)
                    return 0

                with self.subTest(reason=reason), patch.object(ctypes, "WinDLL", side_effect=[kernel, native]), \
                        patch.object(kernel, "WriteFile", side_effect=deny_write), \
                        patch.object(kernel, "CloseHandle", side_effect=fail_directory_close):
                    with self.assertRaises(cli._AttachFailure) as result:
                        with cli._windows_lib() as publish:
                            if reason == "input-denied":
                                raise cli._AttachFailure("RESTRICTED", reason)
                            publish(self.approved)
                    self.assertEqual((result.exception.status, result.exception.reason),
                                     ("PARTIAL", reason + "-cleanup-incomplete"))
                    self.assertEqual(list(self.lib.iterdir()), [keep])
                    self.assertEqual(keep.read_bytes(), b"keep")
        finally:
            os.chdir(cwd)

    def test_open_lib_cannot_be_moved(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        cwd = os.getcwd()
        moved = self.project / "moved"
        try:
            os.chdir(self.project)
            with cli._windows_lib() as publish:
                with self.assertRaises(PermissionError):
                    self.lib.rename(moved)
                publish(self.approved)
            self.lib.rename(moved)
            self.assertEqual((moved / ATTACHED.name).read_bytes(), self.approved)
        finally:
            os.chdir(cwd)

    def test_private_lib_consumers(self):
        self.check_consumers()

    def test_missing_approval_mismatch_truncation_and_protected_mode(self):
        self.assert_failure(self.attach(self.approved, pin=""), "INVALID", "invalid-approved-sha256")
        self.assert_failure(self.attach(self.approved, pin=None), "UNKNOWN", "approval-missing")
        self.assert_failure(self.attach(self.alternate), "MISMATCH", "sha256-mismatch")
        self.assert_failure(self.attach(self.approved, max_bytes=1), "PARTIAL", "byte-limit")
        self.assert_failure(self.attach(self.approved, lib=".."), "RESTRICTED", "unsafe-output-directory")
        self.private = False
        self.assert_failure(self.attach(self.approved), "UNSUPPORTED", "output-filesystem")
        self.assertEqual(list(self.lib.iterdir()), [])

    def test_junction_cannot_redirect_install(self):
        outside = self.project / "outside"
        self.lib.rename(outside)
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", "lib", "outside"],
                       cwd=self.project, check=True, capture_output=True)
        try:
            self.assertEqual(self.attach(self.approved)[1]["status"], "RESTRICTED")
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            self.lib.rmdir()

    def test_existing_directory_preserved(self):
        target = self.project / ATTACHED
        target.mkdir()
        (target / "keep").write_bytes(b"previous")
        self.assertEqual(self.attach(self.approved)[1]["status"], "RESTRICTED")
        self.assertEqual((target / "keep").read_bytes(), b"previous")

    def test_exclusive_publication(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.attach, [self.approved, self.approved]))
        self.assertCountEqual([item["status"] for _, item in results], ["ATTACHED", "RESTRICTED"])
        self.assertEqual((self.project / ATTACHED).read_bytes(), self.approved)
        self.assert_directory(self.lib, self.project / ATTACHED, anchor=None)


@unittest.skipUnless(sys.platform == "linux", "Linux private publication")
class LinuxAttachTest(AttachFixture):
    private = True

    def test_private_lib_consumers(self):
        self.check_consumers()

    def test_named_stage_is_exclusive_and_bound_to_open_descriptor(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        original = os.open

        def fallback(path, flags, *args, **kwargs):
            if path == "." and flags & os.O_TMPFILE == os.O_TMPFILE:
                raise OSError(errno.EOPNOTSUPP, "unsupported")
            return original(path, flags, *args, **kwargs)

        with cli._owned_fd(original(self.lib, os.O_RDONLY | os.O_DIRECTORY)) as directory:
            with patch.object(os, "open", fallback):
                with self.assertRaises(cli._AttachFailure) as result:
                    with cli._private_stage(directory) as (fd, name):
                        stage = self.lib / name
                        self.assertEqual(stat.S_IMODE(stage.stat().st_mode), 0o600)
                        stage.rename(self.lib / "old")
                        stage.write_bytes(b"replacement")
                self.assertEqual(result.exception.reason, "stage-replaced")
                self.assertEqual(stage.read_bytes(), b"replacement")
                with patch.object(os, "urandom", return_value=bytes.fromhex(name[5:-4])):
                    with self.assertRaises(FileExistsError):
                        with cli._private_stage(directory):
                            self.fail("clobbered existing stage")
                self.assertEqual(stage.read_bytes(), b"replacement")

    def test_named_stage_reports_both_write_and_cleanup_failure(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        cwd = os.getcwd()
        try:
            os.chdir(self.project)
            with cli._open_lib() as dirs, patch.object(os, "O_TMPFILE", 0):
                with patch.object(os, "write", side_effect=OSError(errno.EIO, "write")), \
                        patch.object(os, "unlink", side_effect=OSError(errno.EROFS, "cleanup")):
                    with self.assertRaises(cli._AttachFailure) as result:
                        cli._PrivatePublication().publish(*dirs, self.approved)
            self.assertEqual((result.exception.status, result.exception.reason),
                             ("PARTIAL", "output-incomplete-stage-unconfirmed"))
            stage, = self.lib.iterdir()
            self.assertRegex(stage.name, r"^\.sdk-[0-9a-f]{32}\.tmp$")
            self.assertEqual(stage.read_bytes(), b"")
        finally:
            os.chdir(cwd)

    def test_path_check_and_cleanup_both_fail_after_link(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        cwd, link = os.getcwd(), os.link

        def change_permissions(*args, **kwargs):
            link(*args, **kwargs)
            self.lib.chmod(0o777)

        try:
            os.chdir(self.project)
            with cli._open_lib() as dirs, patch.object(os, "O_TMPFILE", 0):
                with patch.object(os, "link", change_permissions), \
                        patch.object(os, "unlink", side_effect=OSError(errno.EROFS, "cleanup")):
                    with self.assertRaises(cli._AttachFailure) as result:
                        cli._PrivatePublication().publish(*dirs, self.approved)
            self.assertEqual((result.exception.status, result.exception.reason),
                             ("PARTIAL", "published-path-unconfirmed-stage-unconfirmed"))
            final = self.project / ATTACHED
            stage, = set(self.lib.iterdir()) - {final}
            self.assertTrue(stage.samefile(final))
            self.assertEqual(final.read_bytes(), self.approved)
        finally:
            self.lib.chmod(0o700)
            os.chdir(cwd)

    def test_named_stage_final_check_reports_possible_output(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        cwd, unlink = os.getcwd(), os.unlink

        def change_permissions(name, **kwargs):
            unlink(name, **kwargs)
            self.lib.chmod(0o777)

        try:
            os.chdir(self.project)
            with cli._open_lib() as dirs, patch.object(os, "unlink", change_permissions):
                with patch.object(os, "O_TMPFILE", 0), self.assertRaises(cli._AttachFailure) as result:
                    cli._PrivatePublication().publish(*dirs, self.approved)
            self.assertEqual((result.exception.status, result.exception.reason),
                             ("PARTIAL", "output-unconfirmed"))
            self.assertEqual((self.project / ATTACHED).read_bytes(), self.approved)
        finally:
            self.lib.chmod(0o700)
            os.chdir(cwd)

    def test_linux_guide(self):
        source = self.project / "input SDK.jar"
        source.write_bytes(self.approved)
        command, _ = documented_commands()
        env = dict(self.env, SDK_RECEIPT_TOOL=str(self.cli), SDK_RECEIPT_PYTHON=sys.executable,
                   SDK_JAR=str(source), SELECTED_RELEASE_ID=RELEASE, APPROVED_RELEASE_ID=RELEASE,
                   APPROVED_SHA256=self.approval, SDK_PUBLICATION="private")
        result = subprocess.run(["/bin/sh", "-c", command], cwd=self.project, env=env,
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "ATTACHED")
        self.assertEqual((self.project / ATTACHED).read_bytes(), self.approved)

    def test_never_downgrade_protected_mode(self):
        result = subprocess.run([arg for arg in self.attach_command() if arg != "--private-lib"]
                                + ["--keep-lib-protected"], cwd=self.project, env=self.env,
                                input=self.approved, capture_output=True, timeout=15)
        self.assert_failure(self.parse_result(result.returncode, result.stdout, result.stderr),
                            "UNSUPPORTED", "output-filesystem")
        self.assertEqual(list(self.lib.iterdir()), [])

    def test_permissions_links_and_approval(self):
        self.assert_failure(self.attach(self.approved, pin=None), "UNKNOWN", "approval-missing")
        self.assert_failure(self.attach(self.approved, max_bytes=1), "PARTIAL", "byte-limit")
        self.lib.chmod(0o777)
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "output-directory-permissions")
        self.lib.chmod(0o700)
        outside = self.project / "unrelated"
        outside.write_bytes(b"existing")
        (self.project / ATTACHED).symlink_to(outside)
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "output-symlink")
        (self.project / ATTACHED).unlink()
        self.lib.rename(self.project / "other")
        self.lib.symlink_to("other")
        self.assertEqual(self.attach(self.approved)[1]["status"], "RESTRICTED")
        self.assertEqual(outside.read_bytes(), b"existing")
        self.assertEqual(list(self.lib.iterdir()), [])

    def test_denied_input_directory_and_acl_preserve_existing_data(self):
        keep = self.lib / "existing"
        keep.write_bytes(b"keep")
        with (self.project / "write-only").open("wb") as source:
            self.assert_failure(self.attach(stdin=source), "RESTRICTED", "input-denied")
        self.lib.chmod(0o500)
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "output-denied")
        self.lib.chmod(0o700)
        # Linux POSIX default ACL with owner rwx and no group/other rights.
        acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", tag, perm, 0xffffffff)
                                               for tag, perm in ((1, 7), (4, 0), (32, 0)))
        os.setxattr(self.lib, "system.posix_acl_default", acl)
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "output-acl")
        self.assertEqual(list(self.lib.iterdir()), [keep])
        self.assertEqual(keep.read_bytes(), b"keep")

    def test_ordinary_directory_cannot_supply_descriptor_links(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        real_open = os.open

        def substitute(path, flags, *args, **kwargs):
            if path == "/proc/self/fd":
                path = self.project
            return real_open(path, flags, *args, **kwargs)

        with tempfile.TemporaryFile(dir=self.project) as file:
            (self.project / str(file.fileno())).write_bytes(b"wrong")
            with patch.object(os, "open", substitute):
                with self.assertRaises(cli._AttachFailure) as result:
                    with cli._proc_source(file.fileno()):
                        self.fail("accepted a substitute directory")
            self.assertEqual(result.exception.status, "UNSUPPORTED")

    def test_procfs_failure_precedes_publication(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        cwd = os.getcwd()
        try:
            os.chdir(self.project)
            for error, status, reason in ((errno.EACCES, "RESTRICTED", "output-denied"),
                                          (errno.EIO, "PARTIAL", "output-incomplete")):
                with self.subTest(error=error), cli._open_lib() as dirs, patch.object(ctypes, "CDLL") as libc:
                    libc.return_value.fstatfs.return_value = -1
                    with patch.object(ctypes, "get_errno", return_value=error):
                        with self.assertRaises(cli._AttachFailure) as result:
                            cli._PrivatePublication().publish(*dirs, self.approved)
                    self.assertEqual((result.exception.status, result.exception.reason), (status, reason))
                    self.assertEqual(list(self.lib.iterdir()), [])
        finally:
            os.chdir(cwd)

    def test_directory_close_after_publication_is_unconfirmed(self):
        from argparse import Namespace
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli

        args = Namespace(approved_release_id=RELEASE, approved_sha256=self.approval, release_id=RELEASE,
                         lib_dir="lib", private_lib=True, max_bytes=len(self.approved))
        cwd, close = os.getcwd(), os.close
        def close_with_error(fd):
            close(fd)
            raise OSError(errno.EIO, "cleanup")

        for owner, method, error, expected in (
            (cli._PrivatePublication, "publish", KeyboardInterrupt(), ("PARTIAL", "interrupted")),
            (cli, "_lock_lib", KeyboardInterrupt(), ("PARTIAL", "interrupted")),
            (cli, "_lock_lib", PermissionError(errno.EACCES, "lock"), ("RESTRICTED", "output-denied")),
        ):
            with self.subTest(method=method, expected=expected):
                try:
                    os.chdir(self.project)
                    with patch.object(cli, "_read_jar", return_value=self.approved), patch.object(
                            owner, method, side_effect=error), patch.object(os, "close", close_with_error):
                        with self.assertRaises(cli._AttachFailure) as result:
                            cli._attach(args)
                finally:
                    os.chdir(cwd)
                self.assertEqual((result.exception.status, result.exception.reason), expected)
                self.assertEqual(list(self.lib.iterdir()), [])

        for target in (".", "lib"):
            for error in (KeyboardInterrupt(), OSError(errno.EIO, "io"), PermissionError(errno.EACCES, "deny")):
                with self.subTest(target=target, error=error), tempfile.TemporaryDirectory(dir=self.work) as tmp:
                    project = Path(tmp)
                    (project / "lib").mkdir(mode=0o700)
                    directory = (project / target).stat()

                    def fail_close(fd):
                        match = os.path.samestat(os.fstat(fd), directory)
                        close(fd)
                        if match:
                            raise error

                    try:
                        os.chdir(project)
                        with patch.object(cli, "_read_jar", return_value=self.approved), patch.object(
                                os, "close", fail_close), self.assertRaises(cli._AttachFailure) as result:
                            cli._attach(args)
                    finally:
                        os.chdir(cwd)
                    self.assertEqual((result.exception.status, result.exception.reason),
                                     ("PARTIAL", "output-unconfirmed"))
                    self.assertEqual((project / ATTACHED).read_bytes(), self.approved)

    def test_publication_boundary(self):
        from jjamtong.tools.build_inventory import sdk_artifact_receipt as cli
        link, close = os.link, os.close
        for case in ("close", "race", "move", "denied", "interrupted", "missing", "removed"):
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=self.work) as tmp:
                project = Path(tmp)
                lib = project / "lib"
                lib.mkdir(mode=0o700)
                final = project / ATTACHED

                proc_fd = None

                def interrupt_cleanup(fd):
                    close(fd)
                    if case == "close" and fd == proc_fd:
                        raise KeyboardInterrupt

                def publish(*args, **kwargs):
                    nonlocal proc_fd
                    proc_fd = kwargs["src_dir_fd"]
                    if case == "denied":
                        raise PermissionError(errno.EACCES, "denied")
                    if case == "missing":
                        raise FileNotFoundError(errno.ENOENT, "proc unavailable")
                    if case == "removed":
                        for staged in lib.glob(".sdk-*.tmp"):
                            staged.unlink()
                        lib.rmdir()
                    if case == "race":
                        final.write_bytes(b"keep")
                    if case == "move":
                        lib.rename(project / "original")
                        lib.mkdir()
                    link(*args, **kwargs)
                    if case == "interrupted":
                        raise KeyboardInterrupt

                cwd = os.getcwd()
                try:
                    os.chdir(project)
                    with cli._open_lib() as dirs, patch.object(os, "link", publish), patch.object(
                            os, "close", interrupt_cleanup):
                        with self.assertRaises(cli._AttachFailure) as result:
                            cli._PrivatePublication().publish(*dirs, self.approved)
                finally:
                    os.chdir(cwd)
                expected = {"denied": "RESTRICTED", "race": "RESTRICTED", "missing": "UNSUPPORTED",
                            "removed": "RESTRICTED"}
                self.assertEqual(result.exception.status, expected.get(case, "PARTIAL"))
                if case == "move":
                    self.assertEqual((project / "original" / ATTACHED.name).read_bytes(), self.approved)
                    self.assertEqual(result.exception.reason, "published-path-unconfirmed")
                if case == "removed":
                    self.assertEqual(result.exception.reason, "output-directory-changed")
                    self.assertFalse(lib.exists())
                elif case in ("race", "interrupted", "close"):
                    if case != "race":
                        self.assertEqual(result.exception.reason, "output-unconfirmed")
                    self.assertEqual(final.read_bytes(), b"keep" if case == "race" else self.approved)
                else:
                    self.assertEqual(list(lib.iterdir()), [])


@unittest.skipUnless(sys.platform == "darwin", "Darwin protected publication")
class SdkJarAttachTest(AttachFixture):
    private = False

    def setUp(self):
        super().setUp()
        (self.lib / ".keep").touch()
        self.addCleanup(self.clear_test_guards)
        self.protect(self.lib)

    def protect(self, lib):
        os.chflags(lib, lib.stat().st_flags | stat.UF_APPEND)

    def clear_test_guards(self):
        for path in (self.project, *self.project.rglob("*")):
            info = path.lstat()
            flags = info.st_flags & ~(stat.UF_APPEND | stat.UF_IMMUTABLE)
            if flags != info.st_flags:
                os.chflags(path, flags)

    def test_real_sdk_loads_from_single_source_and_separate_consumer_module(self):
        self.check_consumers()

    def test_sdk_path_changed_during_class_definition_is_unconfirmed(self):
        self.assertEqual(self.attach(self.approved),
                         (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                              "releaseId": RELEASE, "sha256": self.approval}))
        attached = self.project / ATTACHED
        os.chflags(attached, 0)  # Let the observing agent change the on-disk file.
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        self.java(["javac", "-Xlint:all", "-Werror", "-cp", ATTACHED,
                   "-d", "classes", "Consumer.java"])
        agent = self.project / "ReplaceDuringLoad.java"
        agent.write_text("""
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.ProtectionDomain;
import java.util.HexFormat;

public final class ReplaceDuringLoad {
    public static void premain(String args, Instrumentation instrumentation) {
        instrumentation.addTransformer(new ClassFileTransformer() {
            @Override
            public byte[] transform(ClassLoader loader, String name, Class<?> oldClass,
                                    ProtectionDomain domain, byte[] bytes) {
                if ("io/jjamtong/evidence/EvidenceLinker".equals(name)) {
                    try {
                        Files.write(Path.of("lib/evidence-contract.jar"),
                                    Files.readAllBytes(Path.of(args)));
                        Files.writeString(Path.of("defined-class.sha256"), HexFormat.of().formatHex(
                            MessageDigest.getInstance("SHA-256").digest(bytes)));
                    } catch (Exception error) {
                        throw new AssertionError(error);
                    }
                }
                return null;
            }
        });
    }
}
""", encoding="utf-8")
        self.java(["javac", "-Xlint:all", "-Werror", "-d", "agent-classes", agent.name])
        manifest = self.project / "agent.mf"
        manifest.write_text("Premain-Class: ReplaceDuringLoad\n", encoding="utf-8")
        self.java(["jar", "--create", "--file", "swap-agent.jar", "--manifest", manifest.name,
                   "-C", "agent-classes", "."])
        alternate = self.project / "other-sdk.jar"
        alternate.write_bytes(self.alternate)
        run = ["java", "-cp", os.pathsep.join(("classes", str(ATTACHED))),
               "sample.attach.Consumer"]
        observed = self.java([run[0], "-javaagent:swap-agent.jar=other-sdk.jar",
                              *run[1:], self.approval], exit_code=1)
        self.assertEqual(attached.read_bytes(), self.alternate)
        self.assertEqual(observed.stdout, "status=UNKNOWN reason=jar-changed\n")
        self.assertEqual(observed.stderr, "")
        class_entry = "io/jjamtong/evidence/EvidenceLinker.class"
        with ZipFile(BytesIO(self.approved)) as approved, ZipFile(BytesIO(self.alternate)) as other:
            approved_class, alternate_class = approved.read(class_entry), other.read(class_entry)
        self.assertNotEqual(approved_class, alternate_class)
        observed_class = self.project / "defined-class.sha256"
        self.assertEqual(observed_class.read_text(encoding="utf-8"), sha256(approved_class).hexdigest())

        (self.project / "approved-sdk.jar").write_bytes(self.approved)
        observed_class.write_text("", encoding="utf-8")
        denied = self.java([run[0], "-javaagent:swap-agent.jar=approved-sdk.jar",
                           *run[1:], self.approval], exit_code=1)
        self.assertEqual(denied.stdout, "status=UNKNOWN reason=sha256-mismatch\n")
        self.assertEqual(denied.stderr, "")
        self.assertEqual(observed_class.read_text(encoding="utf-8"), "")
        self.assertEqual(attached.read_bytes(), self.alternate)

    def test_preloaded_alternate_is_not_used_for_the_verified_sdk_call(self):
        self.assertEqual(self.attach(self.approved),
                         (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                              "releaseId": RELEASE, "sha256": self.approval}))
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        self.java(["javac", "-Xlint:all", "-Werror", "-cp", ATTACHED,
                   "-d", "classes", "Consumer.java"])
        os.chflags(self.lib, 0)
        self.lib.rename(self.project / "approved-lib")
        self.lib.mkdir()
        (self.project / ATTACHED).write_bytes(self.alternate)

        agent = self.project / "PreloadThenSwap.java"
        agent.write_text("""
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.security.ProtectionDomain;
import java.util.HexFormat;

public final class PreloadThenSwap {
    public static void premain(String args, Instrumentation instrumentation) throws Exception {
        instrumentation.addTransformer(new ClassFileTransformer() {
            @Override
            public byte[] transform(ClassLoader loader, String name, Class<?> oldClass,
                                    ProtectionDomain domain, byte[] bytes) {
                if ("io/jjamtong/evidence/EvidenceLinker".equals(name)) {
                    try {
                        String digest = HexFormat.of().formatHex(
                            MessageDigest.getInstance("SHA-256").digest(bytes));
                        String origin = loader == ClassLoader.getSystemClassLoader() ? "system" : "isolated";
                        Files.writeString(Path.of("class-definitions"), origin + " " + digest + "\\n",
                            StandardOpenOption.CREATE, StandardOpenOption.APPEND);
                    } catch (Exception error) {
                        throw new AssertionError(error);
                    }
                }
                return null;
            }
        });
        Class.forName("io.jjamtong.evidence.EvidenceLinker");
        Files.move(Path.of("lib"), Path.of("preloaded-lib"));
        Files.move(Path.of("approved-lib"), Path.of("lib"));
    }
}
""", encoding="utf-8")
        self.java(["javac", "-Xlint:all", "-Werror", "-d", "agent-classes", agent.name])
        manifest = self.project / "agent.mf"
        manifest.write_text("Premain-Class: PreloadThenSwap\n", encoding="utf-8")
        self.java(["jar", "--create", "--file", "preload-agent.jar", "--manifest", manifest.name,
                   "-C", "agent-classes", "."])
        completed = self.java(["java", "-javaagent:preload-agent.jar", "-cp",
                               os.pathsep.join(("classes", str(ATTACHED))),
                               "sample.attach.Consumer", self.approval])
        self.assertEqual(completed.stdout, f"sdkStatus=UNRESOLVED\nloadedJar={ATTACHED}\n"
                         f"loadedSha256={self.approval}\n")
        class_entry = "io/jjamtong/evidence/EvidenceLinker.class"
        with ZipFile(BytesIO(self.approved)) as approved, ZipFile(BytesIO(self.alternate)) as other:
            approved_class = sha256(approved.read(class_entry)).hexdigest()
            alternate_class = sha256(other.read(class_entry)).hexdigest()
        self.assertNotEqual(approved_class, alternate_class)
        self.assertEqual((self.project / "class-definitions").read_text(encoding="utf-8").splitlines(),
                         [f"system {alternate_class}", f"isolated {approved_class}"])
        self.assertEqual((self.project / "preloaded-lib" / ATTACHED.name).read_bytes(), self.alternate)
        self.assertEqual((self.project / ATTACHED).read_bytes(), self.approved)

    def test_documented_shell_command_preserves_approved_path_and_sanitizes_input_denial(self):
        for shell in ("/bin/sh", "/bin/zsh"):
            with self.subTest(shell=shell):
                self.check_documented_shell_command(shell)

    def check_documented_shell_command(self, shell):
        # Shell command substitution would strip this final newline from pwd.
        workspace = self.project / f"approved workspace {Path(shell).name}\n"
        lib = workspace / "lib"
        lib.mkdir(parents=True)
        command, java_command = documented_commands()
        source = workspace / "private source.jar"
        release = "-local:approved SDK"
        # The documented override must work even with no Python launcher on PATH.
        options = dict(self.env, PATH=str(self.work / "home"),
                       SDK_RECEIPT_PYTHON=sys.executable, SDK_RECEIPT_TOOL=str(self.cli),
                       SDK_JAR=str(source), SELECTED_RELEASE_ID=release,
                       APPROVED_RELEASE_ID=release, APPROVED_SHA256=self.approval)

        def documented_attach():
            completed = subprocess.run([shell, "-c", command], cwd=workspace, env=options,
                                       capture_output=True, timeout=15)
            self.assertNotIn(os.fsencode(source.name), completed.stdout + completed.stderr)
            return self.parse_result(completed.returncode, completed.stdout, completed.stderr)

        self.assert_failure(documented_attach(), "RESTRICTED", "input-denied")
        self.assert_directory(lib, anchor=None)
        for key in ("APPROVED_RELEASE_ID", "APPROVED_SHA256"):
            approval = options.pop(key)
            self.assert_failure(documented_attach(), "UNKNOWN", "approval-missing")
            options[key] = approval
        source.write_bytes(self.approved)
        source.chmod(0o000)
        try:
            self.assert_failure(documented_attach(), "RESTRICTED", "input-denied")
            del options["APPROVED_SHA256"]
            self.assert_failure(documented_attach(), "UNKNOWN", "approval-missing")
            self.assert_directory(lib, anchor=None)
        finally:
            source.chmod(0o600)
        options["APPROVED_SHA256"] = self.approval
        source.write_bytes(self.alternate)
        lib_before = lib.stat()
        self.assert_failure(documented_attach(), "MISMATCH", "sha256-mismatch")
        self.assert_directory(lib, anchor=None)
        self.assertEqual(lib.stat().st_ctime_ns, lib_before.st_ctime_ns)
        source.write_bytes(self.approved)
        options["SDK_RECEIPT_PYTHON"] = str(self.project / "missing launcher")
        completed = subprocess.run([shell, "-c", command], cwd=workspace, env=options,
                                   capture_output=True, timeout=15)
        self.assertEqual(completed.returncode, 127)
        self.assertEqual(completed.stdout, b"")
        self.assertEqual(json.loads(completed.stderr), {"status": "FAILED", "reason": "launcher-failed"})
        self.assert_directory(lib, anchor=None)
        options["SDK_RECEIPT_PYTHON"] = sys.executable
        options["SDK_RECEIPT_TOOL"] = str(self.project / "missing script")
        completed = subprocess.run([shell, "-c", command], cwd=workspace, env=options,
                                   capture_output=True, timeout=15)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, b"")
        self.assertEqual(json.loads(completed.stderr), {"status": "FAILED", "reason": "cli-failed"})
        self.assert_directory(lib, anchor=None)
        options["SDK_RECEIPT_TOOL"] = str(self.cli)
        options["PYTHONPROFILEIMPORTTIME"] = "1"
        # The real CLI must write diagnostics on stderr in this environment.
        profiled = subprocess.run(self.attach_command(), input=self.alternate,
                                  cwd=self.project, env=options, capture_output=True, timeout=15)
        self.assertEqual(profiled.returncode, 1, profiled.stdout)
        self.assertEqual(json.loads(profiled.stdout), {"status": "MISMATCH", "reason": "sha256-mismatch"})
        self.assertIn(b"import time:", profiled.stderr)
        source.write_bytes(self.alternate)
        self.assert_failure(documented_attach(), "MISMATCH", "sha256-mismatch")
        self.assert_directory(lib, anchor=None)
        source.write_bytes(self.approved)
        self.assertEqual(documented_attach(),
                         (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                              "releaseId": release, "sha256": self.approval}))
        self.assert_directory(lib, workspace / ATTACHED, self.receipt(lib), self.candidate(lib),
                              anchor=None)
        self.assertEqual(lib.stat().st_flags, lib_before.st_flags | stat.UF_APPEND)
        self.assertEqual((workspace / ATTACHED).read_bytes(), self.approved)
        shutil.copyfile(self.consumer, workspace / "Consumer.java")
        java_env = dict(options, PATH=os.pathsep.join((str(self.java_home / "bin"), self.env["PATH"])))
        completed = subprocess.run([shell, "-c", java_command], cwd=workspace, env=java_env,
                                   capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr, "")
        self.assertEqual(completed.stdout, f"sdkStatus=UNRESOLVED\nloadedJar={ATTACHED}\n"
                         f"loadedSha256={self.approval}\n")

    def test_documented_command_rejects_inconsistent_or_multiple_answers(self):
        command, _ = documented_commands()
        source = self.project / "private source.jar"
        source.write_bytes(self.approved)
        transport = self.project / "invalid-cli-response.py"
        options = dict(self.env, SDK_RECEIPT_PYTHON=sys.executable, SDK_RECEIPT_TOOL=str(transport),
                       SDK_JAR=str(source), SELECTED_RELEASE_ID=RELEASE,
                       APPROVED_RELEASE_ID=RELEASE, APPROVED_SHA256=self.approval)
        attached = {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                    "releaseId": RELEASE, "sha256": self.approval}
        mismatch = {"status": "MISMATCH", "reason": "sha256-mismatch"}
        valid = json.dumps(attached)
        for code, stdout in (
            (0, json.dumps(mismatch)),
            (1, valid),
            (2, json.dumps(mismatch)),
            (0, valid + "\n" + json.dumps(mismatch)),
            (0, '{"status": "MISMATCH", ' + valid[1:]),
            (0, json.dumps(dict(attached, sha256=sha256(self.alternate).hexdigest()))),
            (0, json.dumps(dict(attached, path=str(source)))),
            (0, "\x00" + valid),
        ):
            with self.subTest(code=code, output=stdout):
                transport.write_text(
                    f"import sys\nsys.stderr.write({str(source)!r})\n"
                    f"sys.stdout.write({stdout!r})\nraise SystemExit({code})\n",
                    encoding="utf-8",
                )
                completed = subprocess.run(["/bin/sh", "-c", command], cwd=self.project, env=options,
                                           capture_output=True, timeout=15)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(completed.stdout, b"")
                self.assertEqual(len(completed.stderr.splitlines()), 1)
                self.assertEqual(json.loads(completed.stderr), {"status": "FAILED", "reason": "cli-failed"})
                self.assert_directory(self.lib)

    def test_documented_command_reports_interrupt_while_cli_reads(self):
        command, _ = documented_commands()
        source = self.project / "private input stream"
        os.mkfifo(source, 0o600)
        for shell in ("/bin/sh", "/bin/zsh"):
            with self.subTest(shell=shell):
                before = self.lib.stat()
                self.assert_failure(self.interrupt_documented_command(shell, command, source),
                                    "PARTIAL", "read-incomplete")
                self.assert_directory(self.lib)
                self.assertEqual(self.lib.stat().st_ctime_ns, before.st_ctime_ns)

    def interrupt_documented_command(self, shell, command, source):
        # The isolated runner permits SIGINT only to direct children. This
        # driver forwards the guide's arguments and streams to the real CLI.
        driver = self.project / "interrupt.py"
        driver.write_text(
            """import fcntl, os, signal, struct, subprocess, sys, termios, time
with subprocess.Popen([sys.executable, "-B", "--", os.environ["REAL_CLI"], *sys.argv[1:]]) as cli:
    deadline = time.monotonic() + 10
    while fcntl.ioctl(0, termios.FIONREAD, struct.pack("i", 0)) != bytes(4):
        if cli.poll() is not None or time.monotonic() >= deadline:
            raise RuntimeError("CLI did not consume the first byte")
        time.sleep(0.01)
    cli.send_signal(signal.SIGINT)
    raise SystemExit(cli.wait(timeout=10))
""", encoding="utf-8")
        options = dict(self.env, SDK_RECEIPT_PYTHON=sys.executable,
                       SDK_RECEIPT_TOOL=str(driver), SDK_JAR=str(source),
                       SELECTED_RELEASE_ID=RELEASE, APPROVED_RELEASE_ID=RELEASE,
                       APPROVED_SHA256=self.approval, REAL_CLI=str(self.cli))
        read_fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(read_fd, "rb"), source.open("wb", buffering=0) as writer:
            writer.write(b"x")
            process = subprocess.run(
                [shell, "-c", command], cwd=self.project, env=options, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=25,
            )
        stdout, stderr = process.stdout, process.stderr
        self.assertNotIn(os.fsencode(source.name), stdout + stderr)
        return self.parse_result(process.returncode, stdout, stderr)

    def assert_comment_archive_loads(self, commented):
        pin = sha256(commented).hexdigest()
        self.assert_failure(self.attach(commented[:-1], pin=pin), "PARTIAL", "read-incomplete")
        self.assert_failure(self.attach(commented + b"trailing data", pin=pin),
                            "UNSUPPORTED", "jar-format")
        self.assert_directory(self.lib)
        self.assert_sdk_archive_loads(commented, self.project)

    def assert_sdk_archive_loads(self, artifact, project):
        pin = sha256(artifact).hexdigest()
        self.assertEqual(self.attach(artifact, cwd=project, pin=pin),
                         (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                              "releaseId": RELEASE, "sha256": pin}))
        self.assertEqual((project / ATTACHED).read_bytes(), artifact)
        shutil.copyfile(self.consumer, project / "Consumer.java")
        self.java(["javac", "-Xlint:all", "-Werror", "-cp", ATTACHED,
                   "-d", "classes", "Consumer.java"], cwd=project)
        result = self.java(["java", "-cp", os.pathsep.join(("classes", str(ATTACHED))),
                            "sample.attach.Consumer", pin], cwd=project)
        self.assertEqual(result.stdout, f"sdkStatus=UNRESOLVED\nloadedJar={ATTACHED}\n"
                         f"loadedSha256={pin}\n")

    def test_truncated_zip_comment_is_partial_and_complete_comment_loads_on_jdk21(self):
        source = BytesIO(self.approved)
        with ZipFile(source, "a") as jar:
            jar.comment = b"SDK build receipt"
        self.assert_comment_archive_loads(source.getvalue())

    def test_complete_outer_end_with_invalid_directory_fields_is_unsupported(self):
        end = self.approved.rindex(b"PK\x05\x06")
        size, start = struct.unpack_from("<II", self.approved, end + 12)
        before = self.lib.stat()
        for bad_size in (size, 0, size + 1, 0xffffffff):
            for bad_start in (start, 0, start + 1, 0xffffffff):
                if (bad_size, bad_start) == (size, start):
                    continue
                with self.subTest(size=bad_size, start=bad_start):
                    malformed = bytearray(self.approved)
                    struct.pack_into("<II", malformed, end + 12, bad_size, bad_start)
                    pin = sha256(malformed).hexdigest()
                    self.assert_failure(self.attach(bytes(malformed), pin=pin),
                                        "UNSUPPORTED", "jar-format")
                    for cutoff in (start, end, end + 3, end + 4, len(malformed) - 1):
                        self.assert_failure(self.attach(bytes(malformed[:cutoff]), pin=pin),
                                            "PARTIAL", "read-incomplete")
                    self.assert_directory(self.lib)
                    self.assertEqual(self.lib.stat().st_ctime_ns, before.st_ctime_ns)
        malformed = self.approved[:start] + b"\0" + self.approved[start + 1:]
        self.assert_failure(self.attach(malformed, pin=sha256(malformed).hexdigest()),
                            "UNSUPPORTED", "jar-format")
        for cutoff in (0, 1, 3):
            self.assert_failure(self.attach(self.approved[:cutoff]), "PARTIAL", "read-incomplete")
        self.assert_directory(self.lib)
        self.assert_sdk_archive_loads(self.approved, self.project)

    def test_ambiguous_zip_comment_that_hides_sdk_from_javac_is_rejected(self):
        source = BytesIO(self.approved)
        with ZipFile(source, "a") as jar:
            # This looks like a complete EOCD for an empty ZIP, inside the real comment.
            jar.comment = b"sdk receipt " + b"PK\x05\x06" + b"\0" * 18
        commented = source.getvalue()
        pin = sha256(commented).hexdigest()
        (self.project / "ambiguous.jar").write_bytes(commented)
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        javac = self.java(["javac", "-cp", "ambiguous.jar", "-d", "classes", "Consumer.java"],
                          exit_code=1)
        self.assertIn("package io.jjamtong.evidence does not exist", javac.stderr)
        self.assert_failure(self.attach(commented[:-1], pin=pin), "PARTIAL", "read-incomplete")
        self.assert_failure(self.attach(commented, pin=pin), "UNSUPPORTED", "jar-format")
        self.assert_directory(self.lib)

    def test_zip64_end_record_with_comment_is_bound_to_approval(self):
        source = BytesIO()
        # Use the standard writer's ZIP64 layout for the actual SDK classes
        # without needing a multi-gigabyte archive.
        with ZipFile(BytesIO(self.approved)) as approved, patch("zipfile.ZIP64_LIMIT", 1):
            with ZipFile(source, "w") as archive:
                for name in approved.namelist():
                    archive.writestr(name, approved.read(name))
                archive.comment = b"ZIP64 SDK receipt"
        artifact = source.getvalue()
        self.assertIn(b"PK\x06\x06", artifact)
        bad_locator = bytearray(artifact)
        locator = bad_locator.rindex(b"PK\x06\x07")
        struct.pack_into("<Q", bad_locator, locator + 8, 0)
        self.assert_failure(self.attach(bytes(bad_locator), pin=sha256(bad_locator).hexdigest()),
                            "UNSUPPORTED", "jar-format")
        zip64_end = bad_locator.rindex(b"PK\x06\x06", 0, locator)
        struct.pack_into("<QQ", bad_locator, zip64_end + 40, 0, 0)
        struct.pack_into("<II", bad_locator, locator + 20 + 12, 0, 0)
        pin = sha256(bad_locator).hexdigest()
        self.assert_failure(self.attach(bytes(bad_locator), pin=pin), "UNSUPPORTED", "jar-format")
        self.assert_failure(self.attach(bytes(bad_locator[:-1]), pin=pin), "PARTIAL", "read-incomplete")
        self.assert_directory(self.lib)
        self.assert_comment_archive_loads(artifact)

    def test_truncated_outer_jar_is_partial_even_after_a_complete_embedded_zip(self):
        inner_end = self.alternate.rindex(b"PK\x05\x06")
        damaged_inner = bytearray(self.alternate)
        struct.pack_into("<II", damaged_inner, inner_end + 12, 0, 0)
        for index, nested in enumerate((self.alternate, bytes(damaged_inner), b"PK\x05\x06" + bytes(18))):
            with self.subTest(nested_size=len(nested)):
                project = self.project / f"archive-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                flags = lib.stat().st_flags
                source = BytesIO(self.approved)
                with ZipFile(source, "a") as archive:
                    archive.writestr("examples/snapshot.zip", nested, compress_type=ZIP_STORED)
                    central_start = archive.start_dir
                artifact = source.getvalue()
                self.assertTrue(artifact[:central_start].endswith(nested))
                pin = sha256(artifact).hexdigest()
                for cutoff in (central_start, central_start + 4):
                    self.assert_failure(self.attach(artifact[:cutoff], cwd=project, pin=pin),
                                        "PARTIAL", "read-incomplete")
                    self.assert_directory(lib, anchor=None)
                    self.assertEqual(lib.stat().st_flags, flags)
                bad_outer = bytearray(artifact)
                outer_end = bad_outer.rindex(b"PK\x05\x06")
                self.assertGreater(outer_end, central_start)
                struct.pack_into("<II", bad_outer, outer_end + 12, 0, 0)
                self.assert_failure(self.attach(bytes(bad_outer), cwd=project,
                                                pin=sha256(bad_outer).hexdigest()),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, anchor=None)
                self.assert_sdk_archive_loads(artifact, project)
                self.assertEqual(lib.stat().st_flags, flags | stat.UF_APPEND)

    def test_malformed_central_zip64_extras_are_unsupported_before_publication(self):
        for index, payload in enumerate((b"x", b"y" * 17)):
            with self.subTest(payload_size=len(payload)):
                project = self.project / f"malformed-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                extension = struct.pack("<HH", 0xCAFE, len(payload)) + payload
                resource = ZipInfo(f"metadata/item-{index}.bin")
                resource.extra = extension
                source = BytesIO(self.approved)
                with ZipFile(source, "a") as archive:
                    archive.writestr(resource, b"metadata")
                    central_start = archive.start_dir
                artifact = source.getvalue()
                local, central = artifact[:central_start], artifact[central_start:]
                self.assertEqual(central.count(extension), 1)
                malformed = local + central.replace(extension, b"\x01\x00" + extension[2:])
                with ZipFile(BytesIO(malformed)) as archive:
                    self.assertIsNone(archive.testzip())
                (project / "malformed.jar").write_bytes(malformed)
                shutil.copyfile(self.consumer, project / "Consumer.java")
                javac = self.java(["javac", "-cp", "malformed.jar", "-d", "classes",
                                   "Consumer.java"], cwd=project, exit_code=2)
                self.assertIn("invalid zip64 extra data field size", javac.stderr.lower())
                pin = sha256(malformed).hexdigest()
                self.assert_failure(self.attach(malformed, cwd=project, pin=pin),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, anchor=None)
                self.assert_sdk_archive_loads(artifact, project)

    def test_invalid_entry_name_and_comment_encoding_are_unsupported_on_jdk21(self):
        name = "exports/record.bin"
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        for field in ("name", "comment", "nul"):
            with self.subTest(field=field):
                source = BytesIO(self.approved)
                with ZipFile(source, "a") as archive:
                    entry = ZipInfo(name)
                    if field == "comment":
                        entry.comment = b"label\xff"
                    archive.writestr(entry, b"SDK metadata")
                    directory_start = archive.start_dir
                artifact = source.getvalue()
                if field != "comment":
                    local, central = artifact[:directory_start], artifact[directory_start:]
                    bad_name = name.encode()[:-1] + (b"\0" if field == "nul" else b"\xff")
                    artifact = local.replace(name.encode(), bad_name) + central.replace(name.encode(), bad_name)
                if field != "nul":
                    (self.project / "invalid.jar").write_bytes(artifact)
                    result = self.java(["javac", "-cp", "invalid.jar", "-d", "classes", "Consumer.java"],
                                       exit_code=2)
                    self.assertIn("bad entry name or comment", result.stderr)
                self.assert_failure(self.attach(artifact, pin=sha256(artifact).hexdigest()),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(self.lib)

    def test_jarfile_signature_metadata_is_unsupported_but_nested_resources_load(self):
        for name in ("META-INF/release.SF", "meta-inf/릴리스.rsa", "META-INF/release.DSA",
                     "mEtA-iNf/release.eC"):
            with self.subTest(name=name):
                source = BytesIO(self.approved)
                with ZipFile(source, "a") as archive:
                    archive.writestr(name, b"synthetic signature metadata")
                artifact = source.getvalue()
                self.assert_failure(self.attach(artifact, pin=sha256(artifact).hexdigest()),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(self.lib)
        source = BytesIO(self.approved)
        with ZipFile(source, "a") as archive:
            for resource in ("META-INF/examples/release.SF", "META-INF/release.ſF", "META-ıNF/release.SF"):
                archive.writestr(resource, b"SDK resource")
        self.assert_sdk_archive_loads(source.getvalue(), self.project)

    def sdk_with_manifests(self, *manifests):
        output = BytesIO()
        with ZipFile(BytesIO(self.approved)) as approved, ZipFile(output, "w", ZIP_DEFLATED) as jar:
            for name, manifest in manifests:
                jar.writestr(name, manifest)
            for member in approved.namelist():
                if member != "META-INF/MANIFEST.MF":
                    jar.writestr(member, approved.read(member))
        return output.getvalue()

    def test_malformed_manifests_are_unsupported_before_publication(self):
        main = b"Manifest-Version: 1.0\r\nMulti-Release: false\r\n"
        cases = (
            ("missing separator", "META-INF/MANIFEST.MF", main + b"Broken header\r\n\r\n"),
            ("orphan continuation", "meta-inf/manifest.mf", b" orphan\n" + main + b"\n"),
            ("unnamed section", "META-INF/manifest.mf", main + b"\r\nOther: value\r\n\r\n"),
            ("invalid entry attribute", "META-INF/MANIFEST.MF",
             main + b"\r\nName: metadata/item\r\nBad Name: value\r\n\r\n"),
            ("overlong physical line", "META-INF/MANIFEST.MF",
             main + b"Long: " + b"x" * 512 + b"\r\n\r\n"),
        )
        for index, (label, name, manifest) in enumerate(cases):
            with self.subTest(label=label):
                project = self.project / f"bad-manifest-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                original = lib.stat()
                artifact = self.sdk_with_manifests((name, manifest))
                pin = sha256(artifact).hexdigest()
                (project / "input.jar").write_bytes(artifact)
                shutil.copyfile(self.consumer, project / "Consumer.java")
                javac = subprocess.run(
                    [str(self.java_home / "bin/javac"), "-cp", "input.jar", "-d", "classes",
                     "Consumer.java"], cwd=project, env=self.env, capture_output=True,
                    text=True, timeout=30,
                )
                self.assertNotEqual(javac.returncode, 0)
                self.assertIn("error reading input.jar", javac.stderr)
                self.assert_failure(self.attach(artifact, cwd=project, pin=pin),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, anchor=None)
                after = lib.stat()
                self.assertTrue(os.path.samestat(original, after))
                self.assertEqual((after.st_mtime_ns, after.st_ctime_ns, after.st_flags),
                                 (original.st_mtime_ns, original.st_ctime_ns, original.st_flags))

    def test_documented_attach_rejects_unusable_manifest_class_path(self):
        command, _ = documented_commands()
        to_filesystem_root = b"../" * (len(self.project.parts) + 1)
        entries = (
            ("META-INF/MANIFEST.MF", b"Class-Path: nearby.jar private[dependency].jar",
             b"Illegal character in path"),
            ("meta-inf/manifest.mf", b"cLaSs-PaTh: nested/private%\r\n 2Xdependency.jar",
             b"Malformed escape pair"),
            ("META-INF/MANIFEST.MF", b"Class-Path: local.jar?option=value", b"query component"),
            ("META-INF/MANIFEST.MF", b"Class-Path: local.jar#entry", b"fragment component"),
            ("META-INF/MANIFEST.MF", b"Class-Path: file://localhost/private.jar",
             b"authority component"),
            ("META-INF/MANIFEST.MF", b"Class-Path: " + to_filesystem_root + b".//private.jar",
             b"authority component"),
            ("META-INF/MANIFEST.MF", b"Class-Path: nested/private%00dependency.jar",
             b"Nul character not allowed"),
            ("META-INF/MANIFEST.MF", b"Class-Path: unknown-scheme:private.jar", b"unknown protocol"),
        )
        for index, (name, header, diagnostic) in enumerate(entries):
            with self.subTest(header=header):
                project = self.project / f"app-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                before = lib.stat()
                manifest = b"Manifest-Version: 1.0\r\n" + header + b"\r\n\r\n"
                artifact = self.sdk_with_manifests((name, manifest))
                # Give the compiler's input the same directory depth as the destination.
                source = self.project / f"input-{index}" / "lib" / "approved input.jar"
                source.parent.mkdir(parents=True)
                source.write_bytes(artifact)
                pin = sha256(artifact).hexdigest()
                shutil.copyfile(self.consumer, project / "Consumer.java")
                javac = subprocess.run(
                    [str(self.java_home / "bin/javac"), "-cp", str(source), "-d", "classes",
                     "Consumer.java"], cwd=project, env=self.env, capture_output=True, timeout=30,
                )
                self.assertNotEqual(javac.returncode, 0)
                self.assertIn(diagnostic, javac.stderr)

                env = dict(self.env, SDK_RECEIPT_PYTHON=sys.executable,
                           SDK_RECEIPT_TOOL=str(self.cli), SDK_JAR=str(source),
                           SELECTED_RELEASE_ID=RELEASE, APPROVED_RELEASE_ID=RELEASE,
                           APPROVED_SHA256=pin)
                attached = subprocess.run(["/bin/sh", "-c", command], cwd=project, env=env,
                                          capture_output=True, timeout=15)
                result = self.parse_result(attached.returncode, attached.stdout, attached.stderr)
                self.assert_failure(result, "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, anchor=None)
                after = lib.stat()
                self.assertEqual((after.st_mtime_ns, after.st_ctime_ns, after.st_flags),
                                 (before.st_mtime_ns, before.st_ctime_ns, before.st_flags))

    def test_only_effective_main_class_path_controls_jdk21_classpath(self):
        canonical = ("META-INF/MANIFEST.MF",
                     b"Manifest-Version: 1.0\r\nClass-Path: ../nearby/with%\r\n 20space/\t"
                     b"./../other:optional/ FILE:../extra/local%5Blib%5D/\r\n\r\n"
                     b"Name: metadata/item\r\n"
                     b"Class-Path: invalid[section].jar\r\n\r\n")
        zipfs_only = ("/META-INF//MANIFEST.MF",
                      b"Manifest-Version: 1.0\r\nClass-Path: invalid[alias].jar\r\n\r\n")
        for path in ("nearby/with space", "other:optional", "extra/local[lib]"):
            (self.project / path).mkdir(parents=True)
        self.assert_sdk_archive_loads(self.sdk_with_manifests(canonical, zipfs_only), self.project)

    def test_folded_manifest_and_manifest_free_jar_load_on_jdk21(self):
        title = "관측".encode("utf-8")
        folded = (b"Manifest-Version: 1.0\r\nImplementation-Title: " + title[:2] + b"\r\n "
                  + title[2:] + b"\r\n\r\nnAmE: metadata/\n item\rExtension: value\r\r")
        for layout, manifest in (("continued attributes", folded), ("no manifest", None)):
            with self.subTest(layout=layout):
                project = self.project / layout
                lib = project / "lib"
                lib.mkdir(parents=True)
                manifests = () if manifest is None else (("meta-inf/manifest.mf", manifest),)
                self.assert_sdk_archive_loads(self.sdk_with_manifests(*manifests), project)

    def test_canonical_manifest_with_separate_lowercase_resource_loads_on_jdk21(self):
        resource = ("meta-inf/manifest.mf", b"ordinary resource\n")
        canonical = ("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\r\n\r\n")
        self.assert_sdk_archive_loads(self.sdk_with_manifests(resource, canonical), self.project)

    def test_each_manifest_selected_by_jdk21_must_have_valid_syntax(self):
        valid = b"Manifest-Version: 1.0\r\n\r\n"
        broken = b"broken manifest header\n"
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        for canonical, alternate, exit_code in ((valid, broken, 2), (broken, valid, 4)):
            with self.subTest(canonical=canonical):
                artifact = self.sdk_with_manifests(("META-INF/MANIFEST.MF", canonical),
                                                   ("meta-inf/manifest.mf", alternate))
                (self.project / "invalid-manifest.jar").write_bytes(artifact)
                javac = self.java(["javac", "-cp", "invalid-manifest.jar", "-d", "classes",
                                   "Consumer.java"], exit_code=exit_code)
                self.assertIn("invalid header field", javac.stderr)
                pin = sha256(artifact).hexdigest()
                self.assert_failure(self.attach(artifact, pin=pin), "UNSUPPORTED", "jar-format")
                self.assert_directory(self.lib)

    def test_zipfs_uses_last_normalized_manifest_and_jarfile_uses_raw_path(self):
        valid = b"Manifest-Version: 1.0\r\n\r\n"
        broken = b"broken manifest header\n"
        leading = "/META-INF/MANIFEST.MF"
        repeated = "META-INF//MANIFEST.MF"
        combined = "///META-INF///MANIFEST.MF"
        raw = "meta-inf/manifest.mf"
        directory = "/META-INF//MANIFEST.MF///"
        for index, (manifests, compiler_error) in enumerate((
            (((leading, broken),), "invalid header field"),
            (((repeated, broken),), "invalid header field"),
            (((leading, valid),), None),
            (((repeated, valid),), None),
            (((leading, valid), (repeated, valid), (combined, broken)), "invalid header field"),
            (((combined, broken), (repeated, broken), (leading, valid), (raw, valid)), None),
            (((combined, valid), (raw, broken)), "invalid header field"),
            (((leading, valid), (directory, b"")), "is a directory"),
            (((directory, b""), (leading, valid)), None),
        )):
            with self.subTest(entries=[name for name, _ in manifests], error=compiler_error):
                project = self.project / f"aliases-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                before = lib.stat()
                artifact = self.sdk_with_manifests(*manifests)
                if compiler_error is None:
                    self.assert_sdk_archive_loads(artifact, project)
                    self.assertEqual(lib.stat().st_flags, before.st_flags | stat.UF_APPEND)
                else:
                    (project / "input.jar").write_bytes(artifact)
                    shutil.copyfile(self.consumer, project / "Consumer.java")
                    javac = subprocess.run(
                        [str(self.java_home / "bin/javac"), "-cp", "input.jar", "-d", "classes",
                         "Consumer.java"], cwd=project, env=self.env, capture_output=True,
                        text=True, timeout=30,
                    )
                    self.assertNotEqual(javac.returncode, 0)
                    self.assertIn(compiler_error, javac.stderr)
                    self.assert_failure(self.attach(artifact, cwd=project, pin=sha256(artifact).hexdigest()),
                                        "UNSUPPORTED", "jar-format")
                    self.assert_directory(lib, anchor=None)
                    after = lib.stat()
                    self.assertTrue(os.path.samestat(before, after))
                    self.assertEqual((after.st_mtime_ns, after.st_ctime_ns, after.st_flags),
                                     (before.st_mtime_ns, before.st_ctime_ns, before.st_flags))

    def test_manifest_central_size_cannot_hide_bytes_read_by_javac(self):
        valid = b"Manifest-Version: 1.0\r\n\r\n"
        source = self.sdk_with_manifests(("/META-INF//MANIFEST.MF", valid + b"broken header\n"))
        with ZipFile(BytesIO(source)) as archive:
            central_start = archive.start_dir
        # Keep the actual compressed bytes, while making Python's reader stop at the valid prefix.
        artifact = bytearray(source)
        struct.pack_into("<I", artifact, central_start + 16, crc32(valid))
        struct.pack_into("<I", artifact, central_start + 24, len(valid))
        artifact = bytes(artifact)
        with ZipFile(BytesIO(artifact)) as archive:
            self.assertEqual(archive.read("/META-INF//MANIFEST.MF"), valid)
            self.assertIsNone(archive.testzip())
        (self.project / "input.jar").write_bytes(artifact)
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        javac = self.java(["javac", "-cp", "input.jar", "-d", "classes", "Consumer.java"], exit_code=4)
        self.assertIn("invalid manifest format", javac.stderr)
        self.assert_failure(self.attach(artifact, pin=sha256(artifact).hexdigest()),
                            "UNSUPPORTED", "jar-format")
        self.assert_directory(self.lib)

    def test_jdk21_rejects_mismatched_local_crc_size_and_data_descriptor(self):
        source = BytesIO(self.approved)
        with ZipFile(source, "a") as archive:
            archive.writestr("provenance/build.txt", b"local JDK 21 build", compress_type=ZIP_STORED)
            stored = archive.getinfo("provenance/build.txt")
            streamed = next(entry for entry in archive.infolist() if entry.flag_bits & 8)
        artifact = source.getvalue()
        name_size, extra_size = struct.unpack_from("<HH", artifact, streamed.header_offset + 26)
        descriptor = streamed.header_offset + 30 + name_size + extra_size + streamed.compress_size
        self.assertEqual(artifact[descriptor:descriptor + 4], b"PK\x07\x08")
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        attached = self.project / ATTACHED
        # Use the genuine producer artifact to compile the documented consumer.
        attached.write_bytes(self.approved)
        self.java(["javac", "-Xlint:all", "-Werror", "-cp", ATTACHED,
                   "-d", "classes", "Consumer.java"])
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        for field, offset in (("local CRC", stored.header_offset + 14),
                              ("local size", stored.header_offset + 22),
                              ("descriptor CRC", descriptor + 4)):
            with self.subTest(field=field):
                malformed = bytearray(artifact)
                malformed[offset] ^= 1
                pin = sha256(malformed).hexdigest()
                with ZipFile(BytesIO(malformed)) as archive:
                    self.assertIsNone(archive.testzip())
                # The central-directory reader and the JDK stream reader see different metadata.
                attached.write_bytes(malformed)
                result = self.java(["java", "-cp", os.pathsep.join(("classes", str(ATTACHED))),
                                    "sample.attach.Consumer", pin], exit_code=1)
                self.assertEqual(result.stdout, "status=UNKNOWN reason=jar-unreadable\n")
                self.assertEqual(result.stderr, "")
                attached.unlink()
                self.assert_failure(self.attach(bytes(malformed), pin=pin), "UNSUPPORTED", "jar-format")
                self.assert_directory(self.lib)

    def test_sdk_classes_relocated_from_their_binary_names_are_unsupported(self):
        for prefix in ("sdk-payload", "distribution/classes", "BOOT-INF/classes", "WEB-INF/classes"):
            with self.subTest(prefix=prefix):
                project = self.project / prefix.split("/")[0]
                lib = project / "lib"
                lib.mkdir(parents=True)
                self.protect(lib)
                tree = project / "jar-tree"
                payload = tree / prefix
                with ZipFile(BytesIO(self.approved)) as archive:
                    for entry in archive.namelist():
                        if not entry.endswith(".class"):
                            continue
                        path = payload / entry
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(archive.read(entry))
                misplaced = tree.with_suffix(".jar")
                self.java(["jar", "--create", "--file", misplaced, "-C", tree, "."])
                shutil.copyfile(self.consumer, project / "Consumer.java")
                javac = self.java(["javac", "-cp", misplaced.name, "-d", "classes", "Consumer.java"],
                                  cwd=project, exit_code=1)
                self.assertIn("package io.jjamtong.evidence does not exist", javac.stderr)
                data = misplaced.read_bytes()
                self.assert_failure(self.attach(data, cwd=project, pin=sha256(data).hexdigest()),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, anchor=None)

    def test_plain_and_class_suffixed_resources_load_on_jdk21(self):
        resources = self.project / "resources"
        with ZipFile(BytesIO(self.approved)) as archive:
            class_name = next(name for name in archive.namelist() if name.endswith(".class"))
            bytecode = archive.read(class_name)
        for entry, data in (("WEB-INF/example.txt", b"web resource"),
                            ("BOOT-INF/conf/example.txt", b"boot resource"),
                            ("WEB-INF/lib/label.jar", b"a resource with a jar suffix"),
                            ("samples/bytecode/Label.class", b"a resource with a class suffix"),
                            (f"fixtures/compiled/{class_name}", bytecode),
                            ("fixtures/bundled-example.jar", self.alternate)):
            resource = resources / entry
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.write_bytes(data)
        jar = self.project / "sdk-with-resources.jar"
        jar.write_bytes(self.approved)
        self.java(["jar", "--update", "--file", jar, "-C", resources, "."])
        self.assert_sdk_archive_loads(jar.read_bytes(), self.project)

    def test_class_path_collisions_are_unsupported_before_publication(self):
        with ZipFile(BytesIO(self.approved)) as jar:
            class_name = next(name for name in jar.namelist() if name.endswith("/EvidenceLinker.class"))
        aliases = (class_name + "/", class_name.replace("/", "//", 1), "/" + class_name)
        for index, alias in enumerate(aliases):
            with self.subTest(alias=alias):
                project = self.project / f"class-alias-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                retained = lib / "retained.txt"
                retained.write_bytes(b"existing project data")
                before = lib.stat()
                source = BytesIO(self.approved)
                with ZipFile(source, "a") as jar:
                    jar.writestr(alias, b"" if alias.endswith("/") else b"not a class file")
                artifact = source.getvalue()
                (project / "input.jar").write_bytes(artifact)
                shutil.copyfile(self.consumer, project / "Consumer.java")
                javac = subprocess.run(
                    [str(self.java_home / "bin/javac"), "-cp", "input.jar", "-d", "classes",
                     "Consumer.java"], cwd=project, env=self.env, capture_output=True,
                    text=True, timeout=30,
                )
                self.assertNotEqual(javac.returncode, 0)
                self.assertIn("EvidenceLinker", javac.stderr)
                self.assert_failure(self.attach(artifact, cwd=project, pin=sha256(artifact).hexdigest()),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, retained, anchor=None)
                self.assertEqual(retained.read_bytes(), b"existing project data")
                after = lib.stat()
                self.assertTrue(os.path.samestat(before, after))
                self.assertEqual((after.st_mtime_ns, after.st_ctime_ns, after.st_flags),
                                 (before.st_mtime_ns, before.st_ctime_ns, before.st_flags))

    def test_file_at_class_ancestor_is_unsupported_on_jdk21(self):
        with ZipFile(BytesIO(self.approved)) as jar:
            class_name = next(name for name in jar.namelist() if name.endswith("/EvidenceLinker.class"))
            package = class_name.rsplit("/", 1)[0]
            ancestor = package.rsplit("/", 1)[0]
            entries = [(entry, jar.read(entry)) for entry in jar.infolist()]
        alias = "/" + ancestor.replace("/", "//")
        for index, (file_name, keep_directories) in enumerate(((package, True), (alias, False))):
            with self.subTest(file=file_name, explicit_directories=keep_directories):
                project = self.project / f"package-shadow-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                retained = lib / "retained.txt"
                retained.write_bytes(b"existing project data")
                before = lib.stat()
                archive = BytesIO()
                with ZipFile(archive, "w") as jar:
                    for entry, contents in entries:
                        if keep_directories or not entry.is_dir():
                            jar.writestr(entry, contents)
                    jar.writestr(file_name, b"file blocks the package")
                artifact = archive.getvalue()
                (project / "input.jar").write_bytes(artifact)
                shutil.copyfile(self.consumer, project / "Consumer.java")
                javac = self.java(["javac", "-cp", "input.jar", "-d", "classes", "Consumer.java"],
                                  cwd=project, exit_code=1)
                self.assertIn("package " + package.replace("/", ".") + " does not exist", javac.stderr)
                self.assert_failure(self.attach(artifact, cwd=project, pin=sha256(artifact).hexdigest()),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, retained, anchor=None)
                self.assertEqual(retained.read_bytes(), b"existing project data")
                after = lib.stat()
                self.assertTrue(os.path.samestat(before, after))
                self.assertEqual((after.st_mtime_ns, after.st_ctime_ns, after.st_flags),
                                 (before.st_mtime_ns, before.st_ctime_ns, before.st_flags))

        archive = BytesIO()
        with ZipFile(archive, "w") as jar:
            jar.writestr(alias, b"the later directory takes precedence")
            jar.writestr(package + "-notes", b"an unrelated file with a common prefix")
            jar.writestr(ancestor + "/", b"")
            for entry, contents in entries:
                if not entry.is_dir():
                    jar.writestr(entry, contents)
        self.assert_sdk_archive_loads(archive.getvalue(), self.project)

    def test_dot_path_components_in_jar_entries_are_unsupported_on_jdk21(self):
        resource = b"SDK resource receipt"
        shutil.copyfile(self.consumer, self.project / "Consumer.java")
        for index, name in enumerate(("./resources/receipt.txt", "resources/../receipt.txt",
                                      "META-INF/services/./", "resources/labels/..")):
            with self.subTest(entry=name):
                project = self.project / f"invalid-entry-{index}"
                lib = project / "lib"
                lib.mkdir(parents=True)
                original = lib.stat()
                source = BytesIO(self.approved)
                with ZipFile(source, "a") as jar:
                    jar.writestr(name, b"" if name.endswith("/") else resource)
                artifact = source.getvalue()
                pin = sha256(artifact).hexdigest()
                (project / "input.jar").write_bytes(artifact)
                javac = subprocess.run(
                    [str(self.java_home / "bin/javac"), "-cp", str(project / "input.jar"),
                     "-d", "classes", "Consumer.java"], cwd=self.project, env=self.env,
                    capture_output=True, text=True, timeout=30,
                )
                self.assertNotEqual(javac.returncode, 0)
                self.assertIn("has a '.' or '..' element in its name", javac.stderr)
                self.assert_failure(self.attach(artifact, cwd=project, pin=pin),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(lib, anchor=None)
                after = lib.stat()
                self.assertTrue(os.path.samestat(original, after))
                self.assertEqual((after.st_mtime_ns, after.st_ctime_ns, after.st_flags),
                                 (original.st_mtime_ns, original.st_ctime_ns, original.st_flags))

        source = BytesIO(self.approved)
        with ZipFile(source, "a") as jar:
            jar.writestr("resources/receipt.txt", resource)
            jar.writestr("resources/.metadata/receipt..txt", resource)
        artifact = source.getvalue()
        pin = sha256(artifact).hexdigest()
        self.assertEqual(self.attach(artifact, pin=pin),
                         (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                              "releaseId": RELEASE, "sha256": pin}))
        self.assertEqual((self.project / ATTACHED).read_bytes(), artifact)
        self.java(["javac", "-Xlint:all", "-Werror", "-cp", ATTACHED,
                   "-d", "classes", "Consumer.java"])
        result = self.java(["java", "-cp", os.pathsep.join(("classes", str(ATTACHED))),
                            "sample.attach.Consumer", pin])
        self.assertEqual(result.stdout, f"sdkStatus=UNRESOLVED\nloadedJar={ATTACHED}\n"
                         f"loadedSha256={pin}\n")

    def test_embedded_jdk_jars_in_boot_and_web_library_paths_are_unsupported(self):
        for directory in ("BOOT-INF/lib", "WEB-INF/lib", "WEB-INF/lib-provided"):
            with self.subTest(directory=directory):
                resources = self.project / "resources"
                nested = resources / directory / "dependency.jar"
                nested.parent.mkdir(parents=True)
                nested.write_bytes(self.alternate)
                jar = self.project / "sdk-with-dependency.jar"
                jar.write_bytes(self.approved)
                self.java(["jar", "--update", "--file", jar, "-C", resources, directory])
                data = jar.read_bytes()
                self.assert_failure(self.attach(data, pin=sha256(data).hexdigest()),
                                    "UNSUPPORTED", "jar-format")
                self.assert_directory(self.lib)

    def test_classpath_binary_names_support_nested_classes_and_unicode(self):
        app = self.project / "Gauge.java"
        app.write_text("""
package 예제.𐐀;
public class Gauge {
    private static class Reading {
        static String value() { return "gauge online"; }
    }
    public static void main(String[] args) { System.out.println(Reading.value()); }
}
""", encoding="utf-8")
        self.java(["javac", "-encoding", "UTF-8", "-Xlint:all", "-Werror", "-d", "classes", app.name])
        self.java(["jar", "--create", "--file", "gauge.jar", "-C", "classes", "."])
        data = (self.project / "gauge.jar").read_bytes()
        pin = sha256(data).hexdigest()
        self.assertEqual(self.attach(data, pin=pin),
                         (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                              "releaseId": RELEASE, "sha256": pin}))
        self.assertEqual((self.project / ATTACHED).read_bytes(), data)
        self.assertEqual(self.java(["java", "-cp", ATTACHED, "예제.𐐀.Gauge"]).stdout, "gauge online\n")

    def test_expanded_byte_limit_does_not_publish_a_matching_archive(self):
        source = BytesIO(self.approved)
        with ZipFile(source, "a", compression=ZIP_DEFLATED) as jar:
            with jar.open("resources/bounded-at-attach.bin", "w") as entry:
                block = bytes(1024 * 1024)
                for _ in range(64):
                    entry.write(block)
        artifact = source.getvalue()
        self.assertLess(len(artifact), 16 * 1024 * 1024)
        self.assert_failure(self.attach(artifact, pin=sha256(artifact).hexdigest()),
                            "PARTIAL", "expanded-byte-limit")
        self.assert_directory(self.lib)

    def test_statuses_and_sanitized_output(self):
        marker = str(self.project / "private-source.jar")
        unsupported = marker.encode()
        nested = BytesIO()
        with ZipFile(nested, "w") as archive:
            archive.writestr("BOOT-INF/lib/dependency.jar", self.approved)
        nested = nested.getvalue()
        disguised = BytesIO()
        with ZipFile(disguised, "w") as archive:
            archive.writestr("sample/NotAClass.class", "plain text")
        disguised = disguised.getvalue()
        for data, options, status, reason in (
            (self.approved, {"approved_release": None}, "UNKNOWN", "approval-missing"),
            (self.approved, {"pin": None}, "UNKNOWN", "approval-missing"),
            (self.approved, {"pin": ""}, "INVALID", "invalid-approved-sha256"),
            (self.approved, {"pin": marker}, "INVALID", "invalid-approved-sha256"),
            (self.approved, {"release": "example:local-sdk:v5"}, "MISMATCH", "release-id-mismatch"),
            (unsupported, {"pin": sha256(unsupported).hexdigest()}, "UNSUPPORTED", "jar-format"),
            (nested, {"pin": sha256(nested).hexdigest()}, "UNSUPPORTED", "jar-format"),
            (disguised, {"pin": sha256(disguised).hexdigest()}, "UNSUPPORTED", "jar-format"),
            (self.approved[: len(self.approved) // 2], {}, "PARTIAL", "read-incomplete"),
            (b"", {}, "PARTIAL", "read-incomplete"),
            (self.approved, {"max_bytes": len(self.approved) - 1}, "PARTIAL", "byte-limit"),
        ):
            with self.subTest(reason=reason):
                self.assert_failure(self.attach(data, **options), status, reason)
                self.assert_directory(self.lib)
        self.assert_failure(self.attach(self.approved, extra=(marker,)), "INVALID",
                            "invalid-arguments", code=2)

    def test_denied_input_and_output_permissions(self):
        source = self.project / "private-input.jar"
        source.write_bytes(self.approved)
        with source.open("ab") as write_only:
            self.assert_failure(self.attach(stdin=write_only), "RESTRICTED", "input-denied")
            self.assert_failure(self.attach(stdin=write_only, pin=None), "UNKNOWN", "approval-missing")
        self.assertEqual(source.read_bytes(), self.approved)
        project = self.project / "denied"
        lib = project / "lib"
        lib.mkdir(parents=True)
        (lib / ".keep").touch()
        lib.chmod(0o500)
        try:
            before = lib.stat()
            self.assert_failure(self.attach(self.approved, cwd=project), "RESTRICTED", "output-denied")
            self.assert_directory(lib)
            self.assertEqual(lib.stat().st_ctime_ns, before.st_ctime_ns)
        finally:
            lib.chmod(0o700)

    def test_write_and_search_without_directory_listing_is_sufficient(self):
        project = self.project / "unlisted"
        lib = project / "lib"
        lib.mkdir(parents=True)
        (lib / ".keep").touch()
        lib.chmod(0o300)
        try:
            self.assertEqual(self.attach(self.approved, cwd=project),
                             (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                  "releaseId": RELEASE, "sha256": self.approval}))
            self.assertEqual((project / ATTACHED).read_bytes(), self.approved)
            self.assertTrue(lib.stat().st_flags & stat.UF_APPEND)
        finally:
            os.chflags(lib, lib.stat().st_flags & ~stat.UF_APPEND)
            lib.chmod(0o700)

    def test_refuses_shared_write_access_to_project_or_lib(self):
        for directory, mode in ((self.project, 0o770), (self.lib, 0o757)):
            with self.subTest(directory=directory.name):
                original = stat.S_IMODE(directory.stat().st_mode)
                flags = directory.stat().st_flags
                os.chflags(directory, flags & ~stat.UF_APPEND)
                directory.chmod(mode)
                os.chflags(directory, flags)
                try:
                    self.assert_failure(self.attach(self.approved), "RESTRICTED",
                                        "output-directory-permissions")
                    self.assert_directory(self.lib)
                finally:
                    os.chflags(directory, flags & ~stat.UF_APPEND)
                    directory.chmod(original)
                    os.chflags(directory, flags)

    def test_adding_protection_requires_explicit_opt_in(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        before = self.lib.stat()
        self.assert_failure(self.attach(self.approved, protect=False), "RESTRICTED",
                            "output-directory-unprotected")
        self.assert_directory(self.lib)
        self.assertEqual(self.lib.stat().st_ctime_ns, before.st_ctime_ns)

    def test_preprotected_lib_can_attach_without_opt_in_and_keeps_existing_flags(self):
        root_flags = self.project.stat().st_flags
        flags = self.lib.stat().st_flags | stat.UF_NODUMP
        os.chflags(self.lib, flags)
        self.assertEqual(self.attach(self.approved, protect=False),
                         (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                              "releaseId": RELEASE, "sha256": self.approval}))
        self.assertEqual(self.lib.stat().st_flags, flags)
        self.assertEqual(self.project.stat().st_flags, root_flags)
        self.assertEqual((self.project / ATTACHED).read_bytes(), self.approved)

    def assert_restricted_acl(self, label, rule):
        project = self.project / label
        lib = project / "lib"
        lib.mkdir(parents=True)
        (lib / ".keep").touch()
        # The Darwin everyone group UUID avoids opening the account directory.
        libc = ctypes.CDLL(None, use_errno=True)
        libc.acl_from_text.argtypes = (ctypes.c_char_p,)
        libc.acl_from_text.restype = ctypes.c_void_p
        libc.acl_set_file.argtypes = (ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
        libc.acl_free.argtypes = (ctypes.c_void_p,)
        acl = libc.acl_from_text(b"!#acl 1\ngroup:ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C:::" + rule + b"\n")
        self.assertTrue(acl, os.strerror(ctypes.get_errno()))
        try:
            self.assertEqual(libc.acl_set_file(os.fsencode(lib), 0x100, acl),
                             0, os.strerror(ctypes.get_errno()))
        finally:
            libc.acl_free(acl)
        self.protect(lib)
        try:
            if rule == b"deny:write":
                with self.assertRaises(PermissionError):
                    self.receipt(lib).touch()
            self.assert_failure(self.attach(self.approved, cwd=project), "RESTRICTED", "output-acl")
            self.assert_directory(lib)
        finally:
            os.chflags(lib, 0)
            subprocess.run(["/bin/chmod", "-N", str(lib)], check=True,
                           capture_output=True, timeout=15)

    def test_darwin_acl_denies_creation(self):
        self.assert_restricted_acl("acl-denied", b"deny:write")

    def test_darwin_acl_refuses_inheritable_write_access(self):
        self.assert_restricted_acl("acl-inherits", b"allow,file_inherit:write")

    def test_empty_lib_replaced_at_exclusive_create_does_not_receive_any_output(self):
        project = self.project / "empty-replaced"
        lib = project / "lib"
        lib.mkdir(parents=True)
        peer = project / "holding" / "incoming"
        peer.mkdir(parents=True)
        replacement = peer.stat()
        result = self.attach_during_publication("""
def before_create():
    lib = destination.parent
    peer = Path("holding/incoming")
    original = lib.stat()
    replacement = peer.stat()
    assert not list(lib.iterdir())
    assert original.st_flags & stat.UF_APPEND
    assert not Path('.').stat().st_flags & stat.UF_APPEND
    real_replace(peer, lib)
    assert os.path.samestat(replacement, lib.stat())
    assert not os.path.samestat(original, lib.stat())
""", cwd=project)
        self.assert_failure(result, "RESTRICTED", "output-directory-changed")
        self.assertTrue(os.path.samestat(replacement, lib.stat()))
        self.assert_directory(lib, anchor=None)
        self.assertFalse(peer.exists())

    def test_refuses_aliases_symlink_directory_and_missing_lib(self):
        other = self.project / "other"
        other_lib = other / "lib"
        other_lib.mkdir(parents=True)
        alias = self.project / "alias"
        alias.symlink_to(other, target_is_directory=True)
        for lib in (self.lib, "./lib", "lib/", "other/lib", "alias/lib", "other/../lib", "../lib"):
            with self.subTest(lib=lib):
                self.assert_failure(self.attach(self.approved, lib=lib),
                                    "RESTRICTED", "unsafe-output-directory")
        linked = self.project / "linked"
        linked.mkdir()
        (linked / "lib").symlink_to(other_lib, target_is_directory=True)
        missing = self.project / "missing"
        missing.mkdir()
        for project in (linked, missing):
            self.assert_failure(self.attach(self.approved, cwd=project),
                                "RESTRICTED", "unsafe-output-directory")
        self.assert_directory(self.lib)
        self.assertEqual(list(other_lib.iterdir()), [])
        self.assertFalse((missing / "lib").exists())

    def test_preserves_existing_and_dangling_output_symlinks(self):
        sensitive = self.project / "private.jar"
        sensitive.write_bytes(b"preserve this")
        for label, target in (("existing", sensitive), ("dangling", self.project / "absent.jar")):
            with self.subTest(label=label):
                project = self.project / label
                lib = project / "lib"
                lib.mkdir(parents=True)
                (lib / ".keep").touch()
                output = project / ATTACHED
                output.symlink_to(target)
                before = lib.stat()
                self.assert_failure(self.attach(self.approved, cwd=project),
                                    "RESTRICTED", "output-symlink")
                self.assertEqual(output.readlink(), target)
                self.assert_directory(lib, output)
                self.assertEqual(lib.stat().st_ctime_ns, before.st_ctime_ns)
                self.assertEqual(sensitive.read_bytes(), b"preserve this")
                self.assertFalse((self.project / "absent.jar").exists())

    def wait_for_input_read(self, reader, process=None):
        deadline = time.monotonic() + 10
        while fcntl.ioctl(reader, termios.FIONREAD, struct.pack("i", 0)) != b"\0" * 4:
            if process is not None and process.poll() is not None:
                stdout, stderr = process.communicate(timeout=5)
                self.fail(f"CLI exited before reading input (exit {process.returncode}): "
                          f"stdout={stdout!r}, stderr={stderr!r}")
            self.assertLess(time.monotonic(), deadline, "CLI did not read input")
            time.sleep(0.01)

    def attach_with_open_stream(self, action, *, cwd=None, finish=True):
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb") as writer:
            with subprocess.Popen(
                self.attach_command(), stdin=reader, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, cwd=cwd or self.project, env=self.env,
            ) as process:
                try:
                    writer.write(self.approved[:1])
                    writer.flush()
                    self.wait_for_input_read(reader, process)
                    action(process)
                    if finish:
                        writer.write(self.approved[1:])
                    writer.close()
                    stdout, stderr = process.communicate(timeout=15)
                except BaseException:
                    process.kill()
                    process.communicate()
                    raise
        return self.parse_result(process.returncode, stdout, stderr)

    def test_interrupt_and_competing_output_while_reading_stdin(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        before = self.lib.stat()
        self.assert_failure(
            self.attach_with_open_stream(lambda process: process.send_signal(signal.SIGINT), finish=False),
            "PARTIAL", "read-incomplete",
        )
        self.assert_directory(self.lib)
        self.assertEqual(self.lib.stat().st_ctime_ns, before.st_ctime_ns)

        destination = self.project / ATTACHED
        sentinel = b"new owner file"
        competing_ctime = []

        def create_competing_output(_):
            destination.write_bytes(sentinel)
            self.assertFalse(self.lib.stat().st_flags & stat.UF_APPEND)
            competing_ctime.append(self.lib.stat().st_ctime_ns)

        self.assert_failure(self.attach_with_open_stream(create_competing_output),
                            "RESTRICTED", "output-exists")
        self.assert_directory(self.lib, destination)
        self.assertEqual(destination.read_bytes(), sentinel)
        self.assertEqual(self.lib.stat().st_ctime_ns, competing_ctime[0])

    def test_moved_lib_and_replacement_are_untouched_when_change_precedes_publication(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        original = self.project / "original-lib"
        sentinel = b"existing JAR in separate directory"

        def move_lib(_):
            self.assertFalse(self.lib.stat().st_flags & stat.UF_APPEND)
            self.lib.rename(original)
            self.lib.mkdir()
            (self.project / ATTACHED).write_bytes(sentinel)

        self.assert_failure(self.attach_with_open_stream(move_lib),
                            "RESTRICTED", "output-directory-changed")
        self.assert_directory(original)
        self.assert_directory(self.lib, self.project / ATTACHED, anchor=None)
        self.assertEqual((self.project / ATTACHED).read_bytes(), sentinel)

    def test_replaced_project_path_is_rejected_before_writing_either_lib(self):
        for component in ("root", "ancestor", "ancestor-symlink"):
            with self.subTest(component=component):
                workspace = self.project / component
                project = workspace / "app"
                lib = project / "lib"
                lib.mkdir(parents=True)
                (lib / ".keep").touch()
                before = lib.stat()
                moved = self.project / f"moved-{component}"
                moved_lib = moved / "lib" if component == "root" else moved / "app" / "lib"

                def replace_project(_):
                    if component == "root":
                        project.rename(moved)
                    else:
                        workspace.rename(moved)
                    if component == "ancestor-symlink":
                        workspace.symlink_to(moved, target_is_directory=True)
                    else:
                        lib.mkdir(parents=True)
                        (project / ATTACHED).write_bytes(self.alternate)

                self.assert_failure(self.attach_with_open_stream(replace_project, cwd=project),
                                    "RESTRICTED", "output-directory-changed")
                self.assert_directory(moved_lib)
                after = moved_lib.stat()
                self.assertTrue(os.path.samestat(after, before))
                self.assertEqual((after.st_flags, after.st_ctime_ns), (before.st_flags, before.st_ctime_ns))
                if component == "ancestor-symlink":
                    self.assertEqual(workspace.readlink(), moved)
                else:
                    self.assert_directory(lib, project / ATTACHED, anchor=None)
                    self.assertEqual((project / ATTACHED).read_bytes(), self.alternate)

    def test_nonblocking_stdin_without_eof_is_incomplete(self):
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb") as writer:
            os.set_blocking(read_fd, False)
            writer.write(self.approved[:4])
            writer.flush()
            self.assert_failure(self.attach(stdin=reader), "PARTIAL", "read-incomplete")
        self.assert_directory(self.lib)

    def attach_during_publication(self, hooks, *, cwd=None):
        # Keep the real CLI, verification and filesystem calls. Interpose at
        # publication boundaries to exercise otherwise timing-sensitive cases.
        wrapper = """
import ctypes
import errno
import fcntl
import os
from pathlib import Path
import runpy
import signal
import stat
import sys

destination = Path("lib/evidence-contract.jar")
receipt = destination.with_name(".sdk-" + sys.argv[sys.argv.index("--approved-sha256") + 1].lower() + ".verified")
candidate = receipt.with_suffix(".candidate")
real_open = os.open
real_stat = os.stat
real_write = os.write
real_fsync = os.fsync
real_replace = os.replace
real_rename = os.rename
real_unlink = os.unlink
real_chflags = os.chflags
real_chmod = os.chmod
created_fd = None
read_fds = {}
readback_seen = False

def before_create():
    pass

def after_create():
    pass

def after_receipt_readback():
    pass

def write(fd, data):
    return real_write(fd, data)

def fsync(fd):
    return real_fsync(fd)

def clone(native, source_fd, dir_fd, name, flags):
    return native(source_fd, dir_fd, name, flags)

def set_flags(native, fd, flags):
    return native(fd, flags)

def observe_create(path, flags, mode=0o777, *, dir_fd=None):
    global created_fd
    if not flags & os.O_CREAT:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if path in (receipt.name, candidate.name, destination.name):
            required = os.O_NOFOLLOW | os.O_NONBLOCK
            assert flags & required == required and flags & os.O_ACCMODE == os.O_RDONLY
            assert dir_fd is not None
            read_fds[path] = fd
        return fd
    required = os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    assert flags & required == required and path == receipt.name and mode == 0o600
    assert dir_fd is not None
    assert os.path.samestat(os.fstat(dir_fd), destination.parent.stat())
    before_create()
    created_fd = real_open(path, flags, mode, dir_fd=dir_fd)
    after_create()
    return created_fd

def observe_receipt_entry(path, *, dir_fd=None, follow_symlinks=True):
    global readback_seen
    info = real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
    if path == receipt.name and dir_fd is not None and not follow_symlinks and not readback_seen:
        readback_seen = True
        after_receipt_readback()
    return info

class ObservedLibc(ctypes.CDLL):
    def __getattr__(self, name):
        native = super().__getattr__(name)
        if name == "fchflags":
            def observed_flags(fd, flags):
                assert not os.path.samestat(os.fstat(fd), Path('.').stat())
                native.argtypes = observed_flags.argtypes
                native.restype = observed_flags.restype
                return set_flags(native, fd, flags)

            return observed_flags
        if name != "fclonefileat":
            return native

        def observed_clone(source_fd, dir_fd, name, flags):
            assert flags == 3
            assert fcntl.fcntl(source_fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
            assert os.path.samestat(os.fstat(dir_fd), destination.parent.stat())
            native.argtypes = observed_clone.argtypes
            native.restype = observed_clone.restype
            sources = {os.fsencode(candidate.name): receipt, os.fsencode(destination.name): candidate}
            source = sources[name]
            assert source_fd == read_fds[source.name]
            assert os.path.samestat(os.fstat(source_fd), source.stat())
            assert source.stat().st_flags & stat.UF_IMMUTABLE
            return clone(native, source_fd, dir_fd, name, flags)

        return observed_clone

def refuse_cleanup(*args, **kwargs):
    raise AssertionError("attach must never delete or rename entries")

unlink = refuse_cleanup
""" + hooks + """
ctypes.CDLL = ObservedLibc
os.open = observe_create
os.stat = observe_receipt_entry
os.supports_dir_fd = (os.supports_dir_fd - {real_open, real_stat, real_unlink}) | {
    observe_create, observe_receipt_entry, unlink,
}
os.supports_follow_symlinks = (os.supports_follow_symlinks - {real_stat}) | {observe_receipt_entry}
os.write = write
os.fsync = fsync
os.unlink = unlink
os.remove = os.rename = os.replace = refuse_cleanup
os.chmod = os.chflags = refuse_cleanup
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        command = self.attach_command()
        completed = subprocess.run([*command[:2], "-c", wrapper, *command[2:]],
                                   input=self.approved, cwd=cwd or self.project, env=self.env,
                                   capture_output=True, timeout=15)
        return self.parse_result(completed.returncode, completed.stdout, completed.stderr)

    def test_atomic_clone_preserves_a_competing_file_or_dangling_symlink(self):
        for label, action, reason in (
            ("file", 'destination.write_bytes(b"competing writer")', "output-exists"),
            ("symlink", 'destination.symlink_to("../outside.jar")', "output-symlink"),
        ):
            with self.subTest(label=label):
                project = self.project / label
                lib = project / "lib"
                lib.mkdir(parents=True)
                original_flags = lib.stat().st_flags
                result = self.attach_during_publication(f"""
def clone(native, source_fd, dir_fd, name, flags):
    assert not destination.exists()
    if name == os.fsencode(destination.name):
        {action}
    return native(source_fd, dir_fd, name, flags)
""", cwd=project)
                self.assert_failure(result, "RESTRICTED", reason)
                self.assertEqual(lib.stat().st_flags, original_flags)
                attached = project / ATTACHED
                self.assert_directory(lib, attached, self.receipt(lib), self.candidate(lib), anchor=None)
                self.assertEqual(self.receipt(lib).read_bytes(), self.approved)
                if label == "file":
                    self.assertEqual(attached.read_bytes(), b"competing writer")
                else:
                    self.assertEqual(attached.readlink(), Path("../outside.jar"))
                    self.assertFalse((project / "outside.jar").exists())

    def test_short_writes_publish_complete_bytes_into_an_empty_lib(self):
        project = self.project / "empty-during-write"
        lib = project / "lib"
        lib.mkdir(parents=True)
        self.protect(lib)
        result = self.attach_during_publication("""
def after_create():
    assert not destination.exists() and receipt.stat().st_size == 0
    assert set(destination.parent.iterdir()) == {receipt}

def write(fd, data):
    assert fd == created_fd and not destination.exists()
    return real_write(fd, data[:17])

def clone(native, source_fd, dir_fd, name, flags):
    assert not destination.exists()
    staged = os.pread(source_fd, os.fstat(source_fd).st_size, 0)
    result = native(source_fd, dir_fd, name, flags)
    assert result == 0 and (destination.parent / os.fsdecode(name)).read_bytes() == staged
    return result
""", cwd=project)
        self.assertEqual(result, (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                     "releaseId": RELEASE, "sha256": self.approval}))
        self.assertEqual((project / ATTACHED).read_bytes(), self.approved)
        self.assert_directory(lib, project / ATTACHED, self.receipt(lib), self.candidate(lib), anchor=None)

    def test_replaced_staging_entry_is_preserved_and_blocks_publication(self):
        result = self.attach_during_publication("""
def after_receipt_readback():
    lib = receipt.parent
    flags = lib.stat().st_flags
    try:
        real_rename(receipt, "retained-original.jar")
    except PermissionError:
        pass
    else:
        raise AssertionError("APFS allowed moving the protected receipt")
    real_chflags(lib, flags & ~stat.UF_APPEND)
    real_rename(receipt, "retained-original.jar")
    receipt.symlink_to("../different-file.jar")
    real_chflags(lib, flags)
""")
        self.assert_failure(result, "PARTIAL", "receipt-unconfirmed")
        self.assert_directory(self.lib, self.receipt())
        self.assertEqual(self.receipt().readlink(), Path("../different-file.jar"))
        self.assertEqual((self.project / "retained-original.jar").read_bytes(), self.approved)

    def test_real_staging_bytes_changed_after_readback_leave_final_name_absent(self):
        (self.project / "other-sdk.jar").write_bytes(self.alternate)
        result = self.attach_during_publication("""
def after_create():
    global staging_writer
    staging_writer = real_open(receipt, os.O_WRONLY)

def after_receipt_readback():
    other = Path("other-sdk.jar").read_bytes()
    assert not destination.exists()
    assert os.pwrite(staging_writer, other, 0) == len(other)
    os.ftruncate(staging_writer, len(other))
    os.close(staging_writer)
    assert receipt.read_bytes() == other
""")
        self.assert_failure(result, "PARTIAL", "receipt-unconfirmed")
        self.assert_directory(self.lib, self.receipt())
        self.assertEqual(self.receipt().read_bytes(), self.alternate)

    def test_destination_replaced_during_final_sync_is_preserved_and_rejected(self):
        incoming = self.project / "holding/other-sdk.jar"
        incoming.parent.mkdir()
        incoming.write_bytes(self.alternate)
        incoming.chmod(0o600)
        competing = incoming.stat()
        result = self.attach_during_publication("""
def fsync(fd):
    if destination.exists() and os.path.samestat(os.fstat(fd), destination.stat()):
        try:
            real_replace("holding/other-sdk.jar", destination)
        except PermissionError:
            pass
        else:
            raise AssertionError("APFS allowed replacement in the protected lib")
        lib = destination.parent
        flags = lib.stat().st_flags
        real_chflags(lib, flags & ~stat.UF_APPEND)
        real_chflags(destination, 0)
        real_replace("holding/other-sdk.jar", destination)
        real_chflags(lib, flags)
    return real_fsync(fd)
""")
        self.assert_failure(result, "PARTIAL", "output-unconfirmed-after-clone")
        attached = self.project / ATTACHED
        self.assertTrue(os.path.samestat(attached.stat(), competing))
        self.assertEqual(attached.read_bytes(), self.alternate)
        self.assertEqual(self.receipt().read_bytes(), self.approved)
        self.assert_directory(self.lib, attached, self.receipt(), self.candidate())

    def test_sigint_immediately_after_final_clone_reports_unconfirmed_publication(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        result = self.attach_during_publication("""
def clone(native, source_fd, dir_fd, name, flags):
    result = native(source_fd, dir_fd, name, flags)
    if name == os.fsencode(destination.name):
        assert result == 0 and destination.read_bytes() == candidate.read_bytes()
        signal.raise_signal(signal.SIGINT)
    return result
""")
        self.assert_failure(result, "PARTIAL", "output-unconfirmed-after-clone")
        self.assertTrue(self.lib.stat().st_flags & stat.UF_APPEND)
        attached = self.project / ATTACHED
        self.assert_directory(self.lib, attached, self.receipt(), self.candidate())
        self.assertEqual(attached.read_bytes(), self.approved)
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "output-exists")
        self.assertEqual(attached.read_bytes(), self.approved)

    def test_nonempty_lib_cannot_be_moved_or_replaced_at_commit(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        lib_before = self.lib.stat()
        incoming = self.project / "holding" / "incoming"
        incoming.mkdir(parents=True)
        root_before = self.project.stat()
        result = self.attach_during_publication("""
def clone(native, source_fd, dir_fd, name, flags):
    lib = destination.parent
    assert lib.stat().st_flags & stat.UF_APPEND
    assert not Path('.').stat().st_flags & stat.UF_APPEND
    try:
        real_rename(lib, "original-lib")
    except PermissionError:
        pass
    else:
        raise AssertionError("APFS moved the protected lib")
    try:
        real_replace("holding/incoming", lib)
    except OSError as error:
        assert error.errno in (errno.ENOTEMPTY, errno.EPERM, errno.EACCES)
    else:
        raise AssertionError("APFS replaced the protected nonempty lib")
    swap = ctypes.CDLL(None, use_errno=True).renamex_np
    swap.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    swap.restype = ctypes.c_int
    assert swap(b"holding/incoming", b"lib", 0x2) == -1  # RENAME_SWAP
    assert ctypes.get_errno() in (errno.EPERM, errno.EACCES)
    return native(source_fd, dir_fd, name, flags)
""")
        self.assertEqual(result, (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                     "releaseId": RELEASE, "sha256": self.approval}))
        self.assert_directory(self.lib, self.project / ATTACHED, self.receipt(), self.candidate())
        self.assert_directory(incoming, anchor=None)
        self.assertFalse((self.project / "original-lib").exists())
        self.assertEqual((self.project / ATTACHED).read_bytes(), self.approved)
        self.assertTrue(os.path.samestat(self.lib.stat(), lib_before))
        self.assertEqual(self.lib.stat().st_flags, lib_before.st_flags | stat.UF_APPEND)
        self.assertEqual(self.project.stat().st_flags, root_before.st_flags)
        self.assertEqual(self.project.stat().st_ctime_ns, root_before.st_ctime_ns)

    def test_concurrent_attach_cannot_use_either_kind_of_protected_lib(self):
        for preprotected in (False, True):
            with self.subTest(preprotected=preprotected):
                project = self.project / ("preprotected" if preprotected else "newly-protected")
                lib = project / "lib"
                lib.mkdir(parents=True)
                if preprotected:
                    self.protect(lib)
                flags = lib.stat().st_flags
                (project / "approved.jar").write_bytes(self.approved)
                command = self.attach_command()
                result = self.attach_during_publication(f"""
import subprocess

def before_create():
    assert destination.parent.stat().st_flags & stat.UF_APPEND
    with open("approved.jar", "rb") as sdk:
        contender = subprocess.run({command!r}, stdin=sdk, capture_output=True, timeout=10)
    assert contender.returncode == 1 and not contender.stderr
    assert contender.stdout == b'{{"status": "RESTRICTED", "reason": "output-busy"}}\\n'
    assert not list(destination.parent.iterdir())
""", cwd=project)
                self.assertEqual(result, (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                              "releaseId": RELEASE, "sha256": self.approval}))
                self.assertEqual(lib.stat().st_flags, flags | stat.UF_APPEND)
                self.assert_directory(lib, project / ATTACHED, self.receipt(lib),
                                      self.candidate(lib), anchor=None)

    def test_interrupt_while_setting_protection_restores_original_flags(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        flags = self.lib.stat().st_flags
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                result = self.attach_during_publication(f"""
def set_flags(native, fd, flags):
    result = native(fd, flags)
    if stat.S_ISDIR(os.fstat(fd).st_mode) and flags & stat.UF_APPEND:
        assert result == 0
        os.kill(os.getpid(), signal.{sig.name})
    return result
""")
                self.assert_failure(result, "PARTIAL", "interrupted")
                self.assertEqual(self.lib.stat().st_flags, flags)
                self.assert_directory(self.lib)

    def test_protection_is_retained_after_the_final_clone_through_cli_completion(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        original = self.lib.stat()
        result = self.attach_during_publication("""
def set_flags(native, fd, flags):
    result = native(fd, flags)
    if stat.S_ISDIR(os.fstat(fd).st_mode) and not flags & stat.UF_APPEND:
        assert result == 0
        real_rename("lib", "moved-lib")
        Path("lib").mkdir()
    return result
""")
        self.assertEqual(result, (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                     "releaseId": RELEASE, "sha256": self.approval}))
        self.assertTrue(os.path.samestat(self.lib.stat(), original))
        self.assertEqual(self.lib.stat().st_flags, original.st_flags | stat.UF_APPEND)
        self.assertFalse((self.project / "moved-lib").exists())
        self.assert_directory(self.lib, self.receipt(), self.candidate(), self.project / ATTACHED)
        self.assertEqual((self.project / ATTACHED).read_bytes(), self.approved)

    def test_replacement_detected_after_candidate_sync_leaves_no_new_final_jar(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        incoming = self.project / "incoming"
        incoming.mkdir()
        competing = incoming / ATTACHED.name
        competing.write_bytes(b"replacement file")
        competing_info = competing.stat()
        original = self.lib.stat()
        replacement = incoming.stat()
        result = self.attach_during_publication("""
def fsync(fd):
    result = real_fsync(fd)
    if candidate.exists() and os.path.samestat(os.fstat(fd), candidate.stat()):
        assert not destination.exists()
        # Simulate an owner explicitly clearing the guard before the final clone.
        lib = destination.parent
        real_chflags(lib, lib.stat().st_flags & ~stat.UF_APPEND)
        real_rename("lib", "original-lib")
        real_rename("incoming", "lib")
    return result
""")
        self.assert_failure(result, "RESTRICTED", "output-directory-changed")
        self.assertTrue(os.path.samestat(self.lib.stat(), replacement))
        self.assert_directory(self.lib, self.project / ATTACHED, anchor=None)
        self.assertTrue(os.path.samestat((self.project / ATTACHED).stat(), competing_info))
        self.assertEqual((self.project / ATTACHED).read_bytes(), b"replacement file")
        original_lib = self.project / "original-lib"
        self.assertTrue(os.path.samestat(original_lib.stat(), original))
        self.assertEqual(original_lib.stat().st_flags, original.st_flags)
        self.assert_directory(original_lib, self.receipt(original_lib), self.candidate(original_lib))
        self.assertFalse((original_lib / ATTACHED.name).exists())
        self.assertEqual(self.receipt(original_lib).read_bytes(), self.approved)
        self.assertEqual(self.candidate(original_lib).read_bytes(), self.approved)

    def test_project_or_ancestor_moved_at_clone_reports_unconfirmed_path(self):
        for move_parent in (False, True):
            with self.subTest(move_parent=move_parent):
                workspace = self.project / ("outer" if move_parent else "inner")
                project = workspace / "app"
                lib = project / "lib"
                lib.mkdir(parents=True)
                original = lib.stat()
                source = workspace if move_parent else project
                suffix = project.relative_to(source)
                replacement = source.with_name("incoming") / suffix / ATTACHED
                replacement.parent.mkdir(parents=True)
                replacement.write_bytes(self.alternate)
                existing = replacement.stat()
                result = self.attach_during_publication(f"""
def clone(native, source_fd, dir_fd, name, flags):
    if name == os.fsencode(destination.name):
        source = Path({str(source)!r})
        real_rename(source, source.with_name("moved"))
        real_rename(source.with_name("incoming"), source)
    return native(source_fd, dir_fd, name, flags)
""", cwd=project)
                self.assert_failure(result, "PARTIAL", "published-path-unconfirmed")
                moved = source.with_name("moved") / suffix / "lib"
                self.assertTrue(os.path.samestat(original, moved.stat()))
                self.assertTrue(moved.stat().st_flags & stat.UF_APPEND)
                jar = moved / ATTACHED.name
                self.assert_directory(moved, jar, self.receipt(moved), self.candidate(moved),
                                      anchor=None)
                self.assertEqual(jar.read_bytes(), self.approved)
                self.assert_directory(lib, project / ATTACHED, anchor=None)
                self.assertTrue(os.path.samestat(existing, (project / ATTACHED).stat()))
                self.assertEqual((project / ATTACHED).read_bytes(), self.alternate)

    def test_project_replaced_after_candidate_sync_leaves_no_new_final_jar(self):
        project = self.project / "publishing"
        lib = project / "lib"
        lib.mkdir(parents=True)
        (lib / ".keep").touch()
        original = lib.stat()
        replacement = self.project / "replacement" / ATTACHED
        replacement.parent.mkdir(parents=True)
        replacement.write_bytes(self.alternate)
        existing = replacement.stat()
        result = self.attach_during_publication("""
def fsync(fd):
    result = real_fsync(fd)
    if fd == read_fds.get(candidate.name):
        project = Path.cwd()
        assert not destination.exists()
        real_rename(project, project.with_name("moved"))
        real_rename(project.with_name("replacement"), project)
    return result
""", cwd=project)
        self.assert_failure(result, "RESTRICTED", "output-directory-changed")
        self.assert_directory(lib, project / ATTACHED, anchor=None)
        self.assertTrue(os.path.samestat((project / ATTACHED).stat(), existing))
        self.assertEqual((project / ATTACHED).read_bytes(), self.alternate)
        moved_lib = self.project / "moved" / "lib"
        self.assert_directory(moved_lib, self.receipt(moved_lib), self.candidate(moved_lib))
        self.assertTrue(os.path.samestat(moved_lib.stat(), original))
        self.assertEqual(moved_lib.stat().st_flags, original.st_flags)

    def test_flag_restoration_failure_reports_partial_with_recovery_reason(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        result = self.attach_during_publication("""
def clone(native, source_fd, dir_fd, name, flags):
    if name == os.fsencode(destination.name):
        ctypes.set_errno(errno.ENOSPC)
        return -1
    return native(source_fd, dir_fd, name, flags)

def set_flags(native, fd, flags):
    if stat.S_ISDIR(os.fstat(fd).st_mode) and not flags & stat.UF_APPEND:
        ctypes.set_errno(errno.EPERM)
        return -1
    return native(fd, flags)
""")
        self.assert_failure(result, "PARTIAL", "lib-protection-restore-failed")
        self.assertTrue(self.lib.stat().st_flags & stat.UF_APPEND)
        self.assert_directory(self.lib, self.receipt(), self.candidate())
        self.assertFalse((self.project / ATTACHED).exists())

    def test_failed_write_retains_partial_receipt_and_other_entries(self):
        os.chflags(self.lib, self.lib.stat().st_flags & ~stat.UF_APPEND)
        peer = self.lib / ".sdk-attach-independent"
        peer.write_bytes(b"independent file")
        result = self.attach_during_publication("""
def write(fd, data):
    assert fd == created_fd
    if os.fstat(fd).st_size == 0:
        lib = destination.parent
        real_chflags(lib, lib.stat().st_flags | stat.UF_NODUMP)
        return real_write(fd, data[:17])
    raise OSError(errno.ENOSPC, "synthetic disk failure")
""")
        self.assert_failure(result, "PARTIAL", "output-incomplete")
        self.assertTrue(self.lib.stat().st_flags & stat.UF_NODUMP)
        self.assertFalse(self.lib.stat().st_flags & stat.UF_APPEND)
        self.assert_directory(self.lib, self.receipt(), peer)
        self.assertEqual(self.receipt().read_bytes(), self.approved[:17])
        self.assertEqual(peer.read_bytes(), b"independent file")
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "receipt-exists")
        self.assert_directory(self.lib, self.receipt(), peer)
        self.assertEqual(self.receipt().read_bytes(), self.approved[:17])

    def test_interrupted_write_retains_only_the_receipt_and_reports_partial(self):
        result = self.attach_during_publication("""
def write(fd, data):
    assert fd == created_fd
    real_write(fd, data[:23])
    raise KeyboardInterrupt
""")
        self.assert_failure(result, "PARTIAL", "output-incomplete")
        self.assert_directory(self.lib, self.receipt())
        self.assertEqual(self.receipt().read_bytes(), self.approved[:23])

    def test_fsync_error_preserves_complete_but_unconfirmed_bytes(self):
        result = self.attach_during_publication("""
def fsync(fd):
    if fd != created_fd:
        raise OSError(errno.EIO, "synthetic directory sync failure")
    return real_fsync(fd)
""")
        self.assert_failure(result, "PARTIAL", "output-incomplete")
        self.assert_directory(self.lib, self.receipt())
        self.assertEqual(self.receipt().read_bytes(), self.approved)

    def test_readback_detects_changed_bytes_without_deleting_them(self):
        result = self.attach_during_publication("""
def fsync(fd):
    if fd == created_fd:
        os.pwrite(fd, b"!", 0)
    return real_fsync(fd)
""")
        self.assert_failure(result, "PARTIAL", "receipt-unconfirmed")
        self.assert_directory(self.lib, self.receipt())
        self.assertEqual(self.receipt().read_bytes(), b"!" + self.approved[1:])

    def test_receipt_with_an_extra_link_before_clone_is_unconfirmed(self):
        result = self.attach_during_publication("""
def after_receipt_readback():
    os.link(receipt, "additional-link.jar")
    assert receipt.stat().st_nlink == 2
""")
        self.assert_failure(result, "PARTIAL", "receipt-unconfirmed")
        self.assert_directory(self.lib, self.receipt())
        link = self.project / "additional-link.jar"
        self.assertTrue(self.receipt().samefile(link))
        self.assertEqual(link.read_bytes(), self.approved)

    def test_umask_that_removes_read_permission_denies_a_fresh_open(self):
        self.assert_failure(self.attach(self.approved, umask=0o777), "RESTRICTED", "output-denied")
        receipt = self.receipt()
        self.assert_directory(self.lib, receipt)
        self.assertEqual(stat.S_IMODE(receipt.stat().st_mode), 0)
        with self.assertRaises(PermissionError), receipt.open("rb"):
            self.fail("The receipt unexpectedly opened")

    def test_zero_umask_keeps_receipt_and_clone_private(self):
        code, result = self.attach(self.approved, umask=0)
        self.assertEqual((code, result), (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                            "releaseId": RELEASE, "sha256": self.approval}))
        attached = self.project / ATTACHED
        self.assert_directory(self.lib, self.receipt(), self.candidate(), attached)
        for file in (self.receipt(), self.candidate(), attached):
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.assertEqual(file.read_bytes(), self.approved)

    def test_readable_receipt_without_owner_write_permission_is_restricted(self):
        self.assert_failure(self.attach(self.approved, umask=0o200), "RESTRICTED",
                            "output-file-permissions")
        receipt = self.receipt()
        self.assert_directory(self.lib, receipt)
        self.assertEqual(stat.S_IMODE(receipt.stat().st_mode), 0o400)
        self.assertEqual(receipt.read_bytes(), self.approved)

    def test_refuses_a_preexisting_receipt_even_with_the_approved_bytes(self):
        receipt = self.receipt()
        receipt.write_bytes(self.approved)
        receipt.chmod(0o600)
        original = receipt.stat()
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "receipt-exists")
        self.assert_directory(self.lib, receipt)
        self.assertTrue(os.path.samestat(original, receipt.stat()))
        self.assertEqual(receipt.read_bytes(), self.approved)

    def test_refuses_a_preexisting_receipt_symlink(self):
        target = self.project / "source-sdk.jar"
        target.write_bytes(self.approved)
        self.receipt().symlink_to(target)
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "receipt-exists")
        self.assert_directory(self.lib, self.receipt())
        self.assertEqual(self.receipt().readlink(), target)
        self.assertEqual(target.read_bytes(), self.approved)

    def test_refuses_an_existing_candidate_and_preserves_its_entry(self):
        candidate = self.candidate()
        candidate.symlink_to("../unavailable.jar")
        original = candidate.lstat()
        self.assert_failure(self.attach(self.approved), "RESTRICTED", "candidate-exists")
        self.assert_directory(self.lib, self.receipt(), candidate)
        self.assertTrue(os.path.samestat(original, candidate.lstat()))
        self.assertEqual(candidate.readlink(), Path("../unavailable.jar"))
        self.assertFalse((self.project / "unavailable.jar").exists())

    def test_clone_errors_preserve_other_entries_and_leave_final_absent(self):
        for error, status, reason in (
            ("ENOTSUP", "UNSUPPORTED", "output-filesystem"),
            ("ENOSPC", "PARTIAL", "output-incomplete"),
            ("EACCES", "RESTRICTED", "output-denied"),
        ):
            with self.subTest(error=error):
                project = self.project / error
                lib = project / "lib"
                lib.mkdir(parents=True)
                self.protect(lib)
                peer = lib / "peer"
                peer.write_bytes(b"keep")
                result = self.attach_during_publication(f"""
def clone(native, source_fd, dir_fd, name, flags):
    ctypes.set_errno(errno.{error})
    return -1
""", cwd=project)
                self.assert_failure(result, status, reason)
                self.assert_directory(lib, self.receipt(lib), peer, anchor=None)
                self.assertEqual(self.receipt(lib).read_bytes(), self.approved)
                self.assertEqual(peer.read_bytes(), b"keep")

    def test_candidate_readability_failure_leaves_final_name_absent(self):
        result = self.attach_during_publication("""
def clone(native, source_fd, dir_fd, name, flags):
    assert name == os.fsencode(candidate.name)
    result = native(source_fd, dir_fd, name, flags)
    assert result == 0 and not destination.exists()
    real_chflags(candidate, 0)
    real_chmod(candidate, 0)
    real_chflags(candidate, stat.UF_IMMUTABLE)
    return result
""")
        self.assert_failure(result, "RESTRICTED", "output-denied")
        self.assert_directory(self.lib, self.receipt(), self.candidate())
        self.assertEqual(self.receipt().read_bytes(), self.approved)
        with self.assertRaises(PermissionError), self.candidate().open("rb"):
            self.fail("The candidate unexpectedly opened")

    def test_existing_writer_changes_receipt_before_candidate_clone_without_publishing(self):
        result = self.attach_during_publication("""
def after_create():
    global staging_writer
    staging_writer = real_open(receipt, os.O_WRONLY)

def clone(native, source_fd, dir_fd, name, flags):
    assert name == os.fsencode(candidate.name) and not destination.exists()
    try:
        assert os.pwrite(staging_writer, b"!", 0) == 1
    finally:
        os.close(staging_writer)
    return native(source_fd, dir_fd, name, flags)
""")
        self.assert_failure(result, "PARTIAL", "receipt-unconfirmed")
        self.assert_directory(self.lib, self.receipt(), self.candidate())
        self.assertEqual(self.candidate().read_bytes(), b"!" + self.approved[1:])

    def test_final_publication_uses_only_the_readable_immutable_candidate(self):
        result = self.attach_during_publication("""
def after_create():
    global staging_writer
    staging_writer = real_open(receipt, os.O_WRONLY)

def clone(native, source_fd, dir_fd, name, flags):
    if name == os.fsencode(destination.name):
        assert not destination.exists()
        try:
            real_open(candidate, os.O_WRONLY)
        except PermissionError:
            pass
        else:
            raise AssertionError("APFS opened the candidate for writing")
        try:
            real_chmod(candidate, 0)
        except PermissionError:
            pass
        else:
            raise AssertionError("APFS made the candidate unreadable")
        try:
            assert os.pwrite(staging_writer, b"!", 0) == 1
        finally:
            os.close(staging_writer)
    return native(source_fd, dir_fd, name, flags)
""")
        self.assertEqual(result, (0, {"status": "ATTACHED", "path": ATTACHED.as_posix(),
                                     "releaseId": RELEASE, "sha256": self.approval}))
        attached = self.project / ATTACHED
        self.assert_directory(self.lib, self.receipt(), self.candidate(), attached)
        self.assertEqual(self.receipt().read_bytes(), b"!" + self.approved[1:])
        self.assertEqual(self.candidate().read_bytes(), self.approved)
        self.assertEqual(attached.read_bytes(), self.approved)


if __name__ == "__main__":
    unittest.main()
