#!/usr/bin/env python3
"""Install an explicitly selected, independently approved OpenTelemetry classpath offline."""

import argparse
from contextlib import contextmanager
import ctypes
import errno
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from build import RELEASE_ID, java_environment

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))
from jjamtong.tools.build_inventory import sdk_artifact_receipt as receipts

ROLES = ("otel-context", "evidence-contract", "otel-api", "otel-context-api", "otel-common")
OTEL_VERSION = "1.66.0"
JARS = tuple(f"{role}.jar" for role in ROLES)
CLASSPATH_FILE = "classpath.txt"
CONSUMER = REPO / "experiments/otel_classpath_install/Consumer.java"
RELEASE_MISMATCH = b"status=MISMATCH reason=adapter-release-mismatch\n"
SIGNALS = {signal.SIGINT, signal.SIGTERM}
DIR_FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW
# Known paths only need directory traversal. Request read access only for the stage we own.
SEARCH_DIR_FLAGS = DIR_FLAGS | getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))


class InstallFailure(Exception):
    def __init__(self, status, reason, role=None):
        self.result = {"status": status, "reason": reason}
        if role is not None:
            self.result["role"] = role


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InstallFailure("INVALID", "invalid-arguments")


def relative_parts(value):
    if (not isinstance(value, str)
            or any(char in ":*\\\u0085\u2028\u2029" or ord(char) < 32
                   or 0xd800 <= ord(char) <= 0xdfff for char in value)
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise InstallFailure("RESTRICTED", "path-out-of-scope")
    return value.split("/")


def artifact_paths(relative):
    return ["/".join((*relative, jar)) for jar in JARS]


def explicit_classpath(paths):
    classpath = os.pathsep.join(paths)
    # javac expands a token starting with @ even when it is the value of -cp.
    return "./" + classpath if classpath.startswith("@") else classpath


@contextmanager
def directory(start, parts, *, flags=SEARCH_DIR_FLAGS, private=False):
    """Walk from an open directory without following links in any component."""
    fd = os.dup(start)
    try:
        for part in parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if private:
                require_private(fd)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def input_directory(root, source):
    if source is None:
        raise InstallFailure("UNKNOWN", "input-missing")
    source = source.absolute()
    if ".." in source.parts:
        raise InstallFailure("RESTRICTED", "path-out-of-scope")
    try:
        with directory(root, source.parts[1:]) as inputs:
            yield inputs
    except FileNotFoundError:
        raise InstallFailure("UNKNOWN", "input-missing") from None
    except PermissionError:
        raise InstallFailure("RESTRICTED", "input-denied") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise InstallFailure("RESTRICTED", "path-out-of-scope") from None
        raise InstallFailure("PARTIAL", "read-incomplete") from None


def read_file(root, value, limit, *, approval=False, jar_role=None):
    *parents, name = relative_parts(value)
    try:
        with directory(root, parents) as parent:
            entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISLNK(entry.st_mode):
                raise InstallFailure("RESTRICTED", "path-out-of-scope")
            if not stat.S_ISREG(entry.st_mode):
                raise InstallFailure("UNSUPPORTED", "input-file-type")
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(fd)
                if not os.path.samestat(entry, opened) or not stat.S_ISREG(opened.st_mode):
                    raise InstallFailure("RESTRICTED", "input-changed")
                if not opened.st_mode & 0o444:
                    raise InstallFailure("RESTRICTED", "input-denied")
                data = stream.read(limit + 1)
                after = os.fstat(fd)
        if (opened.st_size != after.st_size or opened.st_size < len(data)
                or opened.st_mtime_ns != after.st_mtime_ns or opened.st_ctime_ns != after.st_ctime_ns):
            raise InstallFailure("PARTIAL", "read-incomplete")
        if len(data) > limit:
            status = "UNSUPPORTED" if jar_role is not None else "PARTIAL"
            raise InstallFailure(status, "input-byte-limit", jar_role)
        if opened.st_size != len(data):
            raise InstallFailure("PARTIAL", "read-incomplete")
        return data, opened
    except FileNotFoundError:
        raise InstallFailure("UNKNOWN", "approval-missing" if approval else "input-missing") from None
    except PermissionError:
        raise InstallFailure("RESTRICTED", "input-denied") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise InstallFailure("RESTRICTED", "path-out-of-scope") from None
        raise InstallFailure("PARTIAL", "read-incomplete") from None


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def records(root, path, fields, *, approval=False):
    data, info = read_file(root, path, 64 * 1024, approval=approval)
    invalid = "invalid-approval" if approval else "invalid-selection"
    missing = "approval-missing" if approval else "input-missing"
    try:
        entries = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise InstallFailure("INVALID", invalid) from None
    if not isinstance(entries, dict) or entries.keys() - set(ROLES):
        raise InstallFailure("INVALID", invalid)
    for role in ROLES:
        entry = entries.get(role)
        if entry is None:
            raise InstallFailure("UNKNOWN", missing, role)
        if not isinstance(entry, dict) or entry.keys() - fields:
            raise InstallFailure("INVALID", invalid, role)
        if any(entry.get(field) is None for field in fields):
            raise InstallFailure("UNKNOWN", missing, role)
        if any(not isinstance(value, str) for value in entry.values()):
            raise InstallFailure("INVALID", invalid, role)
    return entries, info


def check_jar(data, role):
    try:
        receipts._check_jar(data)
    except receipts._AttachFailure as exc:
        reason = exc.reason if exc.reason == "expanded-byte-limit" else "jar-format"
        raise InstallFailure("UNSUPPORTED", reason, role) from None

    # Reject any manifest spelling either javac's ZipFS or java's JarFile can use.
    # A manifest dependency would make the explicit classpath incomplete.
    with ZipFile(BytesIO(data)) as jar:
        for entry in jar.infolist():
            name = "/".join(filter(None, entry.filename.split("/"))).upper()
            if name == "META-INF/MANIFEST.MF":
                manifest = jar.read(entry).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                if re.search(rb"(?im)^(class-path|multi-release|launcher-agent-class):", manifest):
                    raise InstallFailure("UNSUPPORTED", "jar-manifest", role)


def selected_jars(root, selection_path, approval_path):
    approved, approval_file = records(root, approval_path, {"releaseId", "sha256"}, approval=True)
    selected, selection_file = records(root, selection_path, {"releaseId", "path"})
    if os.path.samestat(approval_file, selection_file):
        raise InstallFailure("INVALID", "separate-approval-required")
    verified = {}
    for role in ROLES:
        item, approval = selected[role], approved[role]
        data, _ = read_file(root, item["path"], receipts._MAX_BYTES, jar_role=role)
        release = item["releaseId"]
        receipt = receipts.verify_sdk_artifact_receipt(approval["releaseId"], approval["sha256"], release, data)
        if not receipt["matched"]:
            reason = receipt["status"]
            status = "MISMATCH" if reason.endswith("-mismatch") else "INVALID"
            raise InstallFailure(status, reason, role)
        if role == ROLES[0] and not RELEASE_ID.fullmatch(release):
            raise InstallFailure("INVALID", "invalid-adapter-release-id", role)
        if role in ROLES[2:] and release != OTEL_VERSION:
            raise InstallFailure("UNSUPPORTED", "otel-version", role)
        check_jar(data, role)
        verified[role] = (data, release, receipt["sha256"])
    return verified


def run_jdk(command, *, cwd=None):
    try:
        env = java_environment()
        if sys.platform == "linux":
            # JDK 21 decodes native path arguments using the process locale.
            env["LC_ALL"] = "C.UTF-8"
        return subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise InstallFailure("UNSUPPORTED", "jdk-unavailable") from None


def java21(home):
    if home is None:
        raise InstallFailure("UNKNOWN", "jdk-missing")
    home = home.absolute()
    java = home / "bin/java"
    javac = java.with_name("javac")
    # Version probes need no project files. HotSpot can fail to resolve its
    # working directory when started beneath search-only directories on macOS.
    for tool, option, prefix in ((java, "-XX:-UsePerfData", rb'(?:openjdk|java) version "'),
                                 (javac, "-J-XX:-UsePerfData", rb"javac ")):
        result = run_jdk([tool, option, "-version"], cwd=home)
        if result.returncode or not re.search(rb"(?m)^" + prefix + rb'21(?:[.\s"]|$)',
                                              result.stdout + result.stderr):
            raise InstallFailure("UNSUPPORTED", "jdk-version")
    return java


def require_destination_absent(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise InstallFailure("RESTRICTED", "output-exists")


def exclusive_rename():
    if sys.platform == "darwin":
        symbol, flags = "renameatx_np", 4  # RENAME_EXCL
    elif sys.platform == "linux":
        symbol, flags = "renameat2", 1  # RENAME_NOREPLACE
    else:
        raise InstallFailure("UNSUPPORTED", "output-filesystem")
    rename = getattr(ctypes.CDLL(None, use_errno=True), symbol, None)
    if rename is None:
        raise InstallFailure("UNSUPPORTED", "output-filesystem")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    return rename, flags


def require_private(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise InstallFailure("RESTRICTED", "output-directory-permissions")
    if sys.platform == "darwin":
        receipts._require_no_acl(fd)


def same_entry(parent, name, info):
    try:
        return os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False))
    except FileNotFoundError:
        return False


@contextmanager
def stage(parent):
    name = ".otel-install-" + token_hex(12)
    os.mkdir(name, 0o700, dir_fd=parent)
    created = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if created.st_mode & 0o700 != 0o700:
        raise InstallFailure("RESTRICTED", "output-denied")
    # An error can leave a private stage. POSIX offers no compare-and-remove
    # operation on its name in a directory shared with another installer.
    with directory(parent, (name,), flags=DIR_FLAGS | os.O_RDONLY, private=True) as fd:
        if not os.path.samestat(created, os.fstat(fd)):
            raise InstallFailure("RESTRICTED", "output-directory-changed")
        yield name, fd


def write_file(parent, name, data):
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(fd)


def check_release_status(result):
    if result.returncode == 1 and not result.stderr and result.stdout == RELEASE_MISMATCH:
        raise InstallFailure("MISMATCH", "adapter-release-mismatch", ROLES[0])


def check_classpath(fd, java, verified):
    command = [
        java, "-XX:-UsePerfData", "-Xverify:all", "--class-path", os.pathsep.join(JARS),
        "--source", "21", CONSUMER, "--check", verified[ROLES[0]][1],
        *(arg for role, jar in zip(ROLES, JARS) for arg in (jar, verified[role][2])),
    ]
    # The trusted source launcher inherits the already opened private stage.
    # It compiles in memory with annotation processing disabled.
    before = os.open(".", SEARCH_DIR_FLAGS)
    try:
        os.fchdir(fd)
        result = run_jdk(command)
    finally:
        os.fchdir(before)
        os.close(before)
    check_release_status(result)
    if result.returncode or result.stdout != b"status=CHECKED\n":
        raise InstallFailure("UNSUPPORTED", "java-classpath")


def confirm_binding(root, project, granted, entry=None):
    changed = InstallFailure("RESTRICTED", "output-directory-changed")
    try:
        with directory(root, project.parts[1:]) as current:
            if not os.path.samestat(os.fstat(granted), os.fstat(current)):
                raise changed
            require_private(current)
            if entry is not None and not same_entry(current, *entry):
                raise changed
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            raise changed from None
        raise


def rename_entry(rename, flags, parent, source, target):
    if rename(parent, os.fsencode(source), parent, os.fsencode(target), flags):
        error = ctypes.get_errno()
        if error == errno.EINVAL:
            raise InstallFailure("UNSUPPORTED", "output-filesystem")
        raise OSError(error, os.strerror(error))


def publish(root, project, granted, name, java, verified):
    confirm_binding(root, project, granted)
    require_destination_absent(granted, name)
    rename, flags = exclusive_rename()
    paths = artifact_paths((name,))
    artifacts = {
        role: {"path": path, "sha256": verified[role][2]}
        for role, path in zip(ROLES, paths)
    }
    classpath = explicit_classpath(paths)
    with stage(granted) as (staged, fd):
        staged_info = os.fstat(fd)
        confirm_binding(root, project, granted, (staged, staged_info))
        for role, jar in zip(ROLES, JARS):
            write_file(fd, jar, verified[role][0])
        write_file(fd, CLASSPATH_FILE, (classpath + "\n").encode("utf-8"))
        try:
            check_classpath(fd, java, verified)
            os.fsync(fd)
        except (InstallFailure, OSError):
            # A move during the probe can itself cause a classpath error.
            confirm_binding(root, project, granted, (staged, staged_info))
            raise
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
            confirm_binding(root, project, granted, (staged, staged_info))
            if signal.sigpending() & SIGNALS:
                raise InstallFailure("PARTIAL", "interrupted")
            try:
                # Both names are direct children of the project directory
                # itself. No intermediate directory can leave the grant.
                rename_entry(rename, flags, granted, staged, name)
            except InterruptedError:
                raise InstallFailure("PARTIAL", "output-unconfirmed") from None
            try:
                confirm_binding(root, project, granted, (name, staged_info))
            except (InstallFailure, receipts._AttachFailure, OSError):
                # The rename may have succeeded. A path check cannot authorize
                # another mutation, including a rollback by the same name.
                raise InstallFailure("PARTIAL", "output-unconfirmed") from None
            finally:
                for sig in SIGNALS:
                    signal.signal(sig, signal.SIG_IGN)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    return {"status": "INSTALLED", "classpath": classpath, "artifacts": artifacts}


def install(args):
    if not args.approval:
        raise InstallFailure("UNKNOWN", "approval-missing")
    if not args.selection or args.input_root is None:
        raise InstallFailure("UNKNOWN", "input-missing")
    if args.project_root is None or args.destination_parent is None or args.install_name is None:
        raise InstallFailure("RESTRICTED", "output-grant-missing")
    parents = [] if args.destination_parent == "." else relative_parts(args.destination_parent)
    if len(relative_parts(args.install_name)) != 1:
        raise InstallFailure("RESTRICTED", "path-out-of-scope")
    project = args.project_root.absolute()
    if project.anchor != "/" or len(project.parts) == 1 or ".." in project.parts:
        raise InstallFailure("RESTRICTED", "path-out-of-scope")
    root = os.open("/", SEARCH_DIR_FLAGS)
    try:
        with directory(root, project.parts[1:]) as granted:
            require_private(granted)
            with directory(granted, parents, private=True) as parent:
                if os.fstat(parent).st_mode & 0o300 != 0o300:
                    raise InstallFailure("RESTRICTED", "output-denied")
            # Exclusive rename guards the final name, but neither native API
            # checks that a separately opened parent is still in the project.
            if parents:
                raise InstallFailure("UNSUPPORTED", "output-scope-unprotected")
            with input_directory(root, args.input_root) as inputs:
                verified = selected_jars(inputs, args.selection, args.approval)
            return publish(root, project, granted, args.install_name, java21(args.java_home), verified)
    finally:
        os.close(root)


def run_example(args):
    if not args.approval:
        raise InstallFailure("UNKNOWN", "approval-missing")
    root = os.open("/", SEARCH_DIR_FLAGS)
    try:
        with input_directory(root, args.input_root) as inputs:
            approved, _ = records(inputs, args.approval, {"releaseId", "sha256"}, approval=True)
    finally:
        os.close(root)
    release = approved[ROLES[0]]["releaseId"]
    pins = [approved[role]["sha256"].lower() for role in ROLES]
    if (not RELEASE_ID.fullmatch(release)
            or any(not item["releaseId"].strip() for item in approved.values())
            or any(not re.fullmatch(r"[0-9a-fA-F]{64}", item["sha256"]) for item in approved.values())):
        raise InstallFailure("INVALID", "invalid-approval")
    if any(approved[role]["releaseId"] != OTEL_VERSION for role in ROLES[2:]):
        raise InstallFailure("UNSUPPORTED", "otel-version")
    if not args.install_dir:
        raise InstallFailure("UNKNOWN", "input-missing")

    relative = relative_parts(args.install_dir)
    paths = artifact_paths(relative)
    classpath = explicit_classpath(paths)
    snapshots = []
    project = os.open(".", SEARCH_DIR_FLAGS)
    try:
        recorded, _ = read_file(project, "/".join((*relative, CLASSPATH_FILE)), 64 * 1024)
        if recorded != (classpath + "\n").encode("utf-8"):
            raise InstallFailure("UNKNOWN", "unexpected-classpath")
        for role, path, pin in zip(ROLES, paths, pins):
            data, _ = read_file(project, path, receipts._MAX_BYTES, jar_role=role)
            if sha256(data).hexdigest() != pin:
                raise InstallFailure("UNKNOWN", "sha256-mismatch")
            check_jar(data, role)
            snapshots.append(data)
    finally:
        os.close(project)

    java = java21(args.java_home)
    with TemporaryDirectory(prefix="otel-example-") as work:
        work = Path(work).resolve()
        (work / "classes").mkdir()
        for jar, data in zip(JARS, snapshots):
            (work / jar).write_bytes(data)
        snapshot_classpath = explicit_classpath(JARS)
        compiled = run_jdk([java.with_name("javac"), "-J-XX:-UsePerfData", "--release", "21", "-proc:none",
                            "-Xlint:all", "-Werror", "-cp", snapshot_classpath,
                            "-d", "classes", CONSUMER], cwd=work)
        if compiled.returncode:
            raise InstallFailure("UNSUPPORTED", "java-classpath")
        result = run_jdk([
            java, "-XX:-UsePerfData", "-cp", os.pathsep.join(("classes", snapshot_classpath)),
            "sample.otelinstall.Consumer", "--snapshot", release,
            *(arg for item in zip(JARS, paths, pins) for arg in item),
        ], cwd=work)
        check_release_status(result)
        expected = ["contextStatus=CONTEXT_AVAILABLE", f"adapterRelease={release}"]
        for role, path, pin in zip(ROLES, paths, pins):
            expected.extend((f"{role}.path={path}", f"{role}.sha256={pin}"))
        output = ("\n".join(expected) + "\n").encode("utf-8")
        if result.returncode or result.stderr or result.stdout != output:
            raise InstallFailure("UNKNOWN", "java-context-unconfirmed")
        return result.stdout


def main():
    example = sys.argv[1:2] == ["run-example"]
    parser = Parser(
        description="Compile and run the local OpenTelemetry example." if example else __doc__,
        epilog=None if example else "Use run-example --help to verify an installation from the project.",
        allow_abbrev=False,
    )
    parser.add_argument("--java-home", type=Path, help="trusted local JDK 21")
    parser.add_argument("--input-root", type=Path, help="directory containing approved offline inputs")
    parser.add_argument("--approval", help="separately obtained release IDs and pins, relative to input root")
    if example:
        parser.add_argument("--install-dir", help="installation directory relative to the current project")
    else:
        parser.add_argument("--selection", help="selected JAR paths and release IDs, relative to input root")
        parser.add_argument("--project-root", type=Path, help="project root used for relative output paths")
        parser.add_argument("--destination-parent", help="authorized publication parent (use '.' for the project root)")
        parser.add_argument("--install-name", help="new direct child name in the project root")
    for sig in SIGNALS:
        signal.signal(sig, signal.default_int_handler)
    try:
        args = parser.parse_args(sys.argv[2:] if example else sys.argv[1:])
        if example:
            sys.stdout.buffer.write(run_example(args))
            return 0
        result = install(args)
    except InstallFailure as exc:
        result = exc.result
    except receipts._AttachFailure as exc:
        result = {"status": exc.status, "reason": exc.reason}
    except KeyboardInterrupt:
        result = {"status": "PARTIAL", "reason": "interrupted"}
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
            result = {"status": "RESTRICTED", "reason": "output-exists"}
        elif exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            result = {"status": "RESTRICTED", "reason": "path-out-of-scope"}
        else:
            failure = receipts._output_error(exc)
            result = {"status": failure.status, "reason": failure.reason}
    if example:
        print(f"status={result['status']} reason={result['reason']}")
        return 1
    print(json.dumps(result))
    return 0 if result["status"] == "INSTALLED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
