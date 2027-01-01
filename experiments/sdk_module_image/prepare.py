"""Prepare a local JDK 21 image from an approved SDK JAR and modular app JARs."""

import argparse
from contextlib import contextmanager
import ctypes
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
from urllib.parse import unquote_to_bytes, urlsplit

from jjamtong.tools.build_inventory.sdk_artifact_receipt import verify_sdk_artifact_receipt


SDK_MODULE = "evidence.contract"
SDK_JAR = "evidence-contract.jar"
MAX_SDK_BYTES = 16 * 1024 * 1024
PROBE_TIMEOUT = 10
LINK_TIMEOUT = 120
STOP_CONFIRM_TIMEOUT = 2
DENIED = {errno.EACCES, errno.EPERM, errno.EROFS}
JDK_OPTIONS = ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH")


class ImageFailure(Exception):
    def __init__(self, status, reason):
        self.status = status
        self.reason = reason


class ToolStopUnconfirmed(ImageFailure):
    """The tool may still be running after a timeout or interruption."""


class PrivateArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        self.print_usage(sys.stderr)
        self.exit(2, "error: invalid arguments\n")


def jar_error(error, role):
    status, detail = ("RESTRICTED", "denied") if error.errno in DENIED else ("PARTIAL", "unreadable")
    return ImageFailure(status, f"{role}-jar-{detail}")


def open_jar(path, role):
    # A pipe or device is outside the input contract and must not block the verifier.
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise ImageFailure("UNKNOWN", f"{role}-jar-missing") from None
    except OSError as error:
        raise jar_error(error, role) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ImageFailure("UNSUPPORTED", f"{role}-jar-type")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def approved_sdk(options):
    if options.approved_release_id is None or options.approved_sha256 is None:
        raise ImageFailure("UNKNOWN", "approval-missing")
    if options.sdk_jar is None:
        raise ImageFailure("UNKNOWN", "sdk-jar-missing")
    try:
        with open_jar(options.sdk_jar, "sdk") as stream:
            contents = stream.read(MAX_SDK_BYTES + 1)
    except OSError as error:
        raise jar_error(error, "sdk") from None
    if len(contents) > MAX_SDK_BYTES:
        raise ImageFailure("PARTIAL", "sdk-jar-byte-limit")
    receipt = verify_sdk_artifact_receipt(
        options.approved_release_id, options.approved_sha256, options.release_id, contents,
    )
    if not receipt["matched"]:
        reason = receipt["status"]
        status = "MISMATCH" if reason in {"release-id-mismatch", "sha256-mismatch"} else "UNKNOWN"
        raise ImageFailure(status, reason)
    return contents, receipt["sha256"]


def sdk_provenance(release_id, digest):
    return {"module": SDK_MODULE, "sha256": digest, "source": "approved-sdk-jar",
            "releaseIdSha256": sha256(os.fsencode(release_id)).hexdigest()}


def run_tool(command, cwd, timeout=PROBE_TIMEOUT):
    env = {key: value for key, value in os.environ.items() if key not in JDK_OPTIONS}
    env["LC_ALL"] = "C.UTF-8" if sys.platform == "linux" else "C"
    # subprocess.run would replace the original timeout with the error from kill()
    # and wait for a process that may still be running.
    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace")
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except BaseException as error:
        try:
            process.kill()
        except PermissionError:
            if process.poll() is None:
                if not isinstance(error, (subprocess.TimeoutExpired, KeyboardInterrupt)):
                    raise
                # A tool can exit once its output reader closes, even when signaling is denied.
                try:
                    process.stdout.close()
                    process.stderr.close()
                    process.wait(timeout=STOP_CONFIRM_TIMEOUT)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    raise ToolStopUnconfirmed(**failure_result(error)) from None
        process.wait()
        raise
    finally:
        process.stdout.close()
        process.stderr.close()
    if process.returncode < 0:
        raise ImageFailure("PARTIAL", "interrupted")
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def modules(result):
    if result.returncode:
        return {}
    return {name: version for name, _, version in
            (line.partition("@") for line in result.stdout.splitlines())}


def is_jdk21(home):
    base = home / "jmods/java.base.jmod"
    # Check the opened file before reading so a FIFO cannot stall JDK selection.
    fd = os.open(base, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.read(fd, 2) != b"JM":
            return False
    finally:
        os.close(fd)
    described = run_tool([home / "bin/jmod", "describe", base], home)
    if described.returncode or not described.stdout.startswith("java.base@21"):
        return False
    java = run_tool([home / "bin/java", "--list-modules"], home)
    jlink = run_tool([home / "bin/jlink", "--version"], home)
    return (re.match(r"^21(?:$|[.+-])", modules(java).get("java.base", "")) is not None
            and jlink.returncode == 0
            and re.match(r"^21(?:$|[.+-])", jlink.stdout.strip()) is not None)


def jdk_home(explicit):
    candidates = (explicit,) if explicit is not None else (
        os.environ.get("JDK21_HOME"), os.environ.get("JAVA_HOME"),
    )
    denied = False
    timed_out = False
    for candidate in dict.fromkeys(candidates):
        if not candidate:
            continue
        try:
            home = Path(candidate).resolve(strict=True)
            if is_jdk21(home):
                return home
        except subprocess.TimeoutExpired:
            timed_out = True
        except OSError as error:
            denied |= error.errno in DENIED
        except RuntimeError:  # Path.resolve() can raise for symlink loops on Python 3.9.
            continue
    if timed_out:
        raise ImageFailure("PARTIAL", "tool-timeout")
    if denied:
        raise ImageFailure("RESTRICTED", "jdk-denied")
    raise ImageFailure("UNSUPPORTED", "jdk-21-unavailable")


def copy_app_jar(source, target, role):
    digest = sha256()
    with open_jar(source, role) as jar, target.open("xb") as staged:
        while True:
            try:
                chunk = jar.read(128 * 1024)
            except OSError as error:
                raise jar_error(error, role) from None
            if not chunk:
                break
            staged.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


def require_jar_module(home, work, jar, module, role):
    described = run_tool(
        [home / "bin/java", "--module-path", jar, "--describe-module", module], work,
    )
    first_line = described.stdout.partition("\n")[0].split()
    if (described.returncode or len(first_line) < 2 or first_line[0].split("@")[0] != module
            or not first_line[1].startswith("file:")):
        raise ImageFailure("UNSUPPORTED", f"{role}-module-unconfirmed")


def stage_modules(options, work, home, sdk_contents):
    # One module-path directory makes the linker's finder reject duplicate descriptors.
    module_path = Path("modules")
    (work / module_path).mkdir()
    jmods = []
    try:
        for module in (home / "jmods").iterdir():
            if module.suffix == ".jmod":
                # Take the OS read-access error before the linker returns a generic failure.
                fd = os.open(module, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise ImageFailure("UNSUPPORTED", "jdk-module-path-unsupported")
                finally:
                    os.close(fd)
                jmods.append(module)
            elif module.suffix == ".jar" or (module / "module-info.class").is_file():
                raise ImageFailure("UNSUPPORTED", "jdk-module-path-unsupported")
    except OSError as error:
        if error.errno in DENIED:
            raise ImageFailure("RESTRICTED", "jdk-denied") from None
        raise
    for jmod in jmods:
        (work / module_path / jmod.name).symlink_to(jmod)
    sdk = module_path / SDK_JAR
    app = module_path / "app.jar"
    (work / sdk).write_bytes(sdk_contents)
    app_digest = copy_app_jar(options.app_jar, work / app, "app")
    dependencies = []
    for index, dependency in enumerate(options.dependency_jar):
        # Explicit modules keep their declared name even when basenames collide.
        jar = module_path / f"dependency-{index}.jar"
        copy_app_jar(dependency, work / jar, "dependency")
        dependencies.append(jar)
    return module_path, sdk, app, app_digest, dependencies


def is_staged_jar(uri, staged):
    # jlink reports a local file URI. Compare filesystem identities across path spellings.
    if re.search(r"[\x00-\x20\x7f?#]|%(?![0-9a-fA-F]{2})", uri):
        return False
    try:
        location = urlsplit(uri)
        if location.scheme != "file" or location.netloc or not location.path.startswith("/"):
            return False
        return os.path.samefile(unquote_to_bytes(location.path), staged)
    except (OSError, ValueError):
        return False


def dependency_module(home, work, jar):
    listed = run_tool([home / "bin/java", "--module-path", jar, "--list-modules"], work)
    if not listed.returncode:
        for line in listed.stdout.splitlines():
            fields = line.split()
            # An explicit JAR has a name (optionally with a version) and a file URI.
            # Automatic modules have a third field and cannot be linked.
            if len(fields) == 2 and is_staged_jar(fields[1], work / jar):
                return fields[0].partition("@")[0]
    raise ImageFailure("UNSUPPORTED", "dependency-module-unconfirmed")


def confirm_link(linked, work, expected, dependencies):
    if linked.returncode:
        text = linked.stdout + linked.stderr
        if "Error: Two versions of module " in text:
            raise ImageFailure("UNSUPPORTED", "duplicate-module")
        if f"automatic module cannot be used with jlink: {SDK_MODULE} from " in text:
            raise ImageFailure("UNSUPPORTED", "sdk-automatic-module")
        raise ImageFailure("PARTIAL", "link-incomplete")

    listed = run_tool([work / "image/bin/java", "--list-modules"], work)
    names = modules(listed).keys()
    if expected.keys() - names:
        raise ImageFailure("PARTIAL", "image-modules-unconfirmed")
    if dependencies.keys() - names:
        raise ImageFailure("UNSUPPORTED", "dependency-module-not-linked")

    expected = {**expected, **dependencies}
    locations = {}
    for line in linked.stdout.splitlines():
        name, _, uri = line.partition(" ")
        if name in expected:
            if name in locations:
                raise ImageFailure("PARTIAL", "linked-module-source-unconfirmed")
            locations[name] = uri
    if locations.keys() != expected.keys() or not all(
            is_staged_jar(locations[name], work / jar) for name, jar in expected.items()):
        raise ImageFailure("PARTIAL", "linked-module-source-unconfirmed")


def confirm_image_app_jar(path, app_digest):
    role = "image-app"
    digest = sha256()
    try:
        with open_jar(path, role) as jar:
            for chunk in iter(lambda: jar.read(128 * 1024), b""):
                digest.update(chunk)
    except OSError as error:
        raise jar_error(error, role) from None
    if digest.hexdigest() != app_digest:
        raise ImageFailure("PARTIAL", "image-app-jar-sha256-mismatch")


def build_image(options, work, home, sdk_contents):
    module_path, sdk, app, app_digest, dependency_jars = stage_modules(options, work, home, sdk_contents)
    require_jar_module(home, work, sdk, SDK_MODULE, "sdk")
    require_jar_module(home, work, app, options.main_module, "app")
    expected = {SDK_MODULE: sdk, options.main_module: app}
    dependencies = {}
    for jar in dependency_jars:
        name = dependency_module(home, work, jar)
        if name in expected or name in dependencies:
            raise ImageFailure("UNSUPPORTED", "duplicate-module")
        dependencies[name] = jar
    linked = run_tool(
        [home / "bin/jlink", "-J-Duser.language=en", "-J-Duser.country=US", "--verbose",
         "--module-path", module_path, "--add-modules", options.main_module,
         "--no-header-files", "--no-man-pages", "--output", "image"],
        work, LINK_TIMEOUT,
    )
    confirm_link(linked, work, expected, dependencies)

    image = work / "image"
    (image / "evidence").mkdir()
    bundled_app = image / "evidence/app.jar"
    (work / app).rename(bundled_app)
    confirm_image_app_jar(bundled_app, app_digest)
    return app_digest


def exclusive_rename():
    # RENAME_EXCL on Darwin and RENAME_NOREPLACE on Linux.
    api = {"darwin": ("renameatx_np", 4), "linux": ("renameat2", 1)}.get(sys.platform)
    if api is None:
        raise ImageFailure("UNSUPPORTED", "exclusive-publication-unavailable")
    name, flag = api
    try:
        rename = getattr(ctypes.CDLL(None, use_errno=True), name)
    except (AttributeError, OSError):
        raise ImageFailure("UNSUPPORTED", "exclusive-publication-unavailable") from None
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    return rename, flag


def require_output_available(output, parent_fd):
    if not os.path.samestat(output.parent.stat(), os.fstat(parent_fd)):
        raise ImageFailure("PARTIAL", "output-location-changed")
    try:
        output.lstat()
    except FileNotFoundError:
        return
    raise ImageFailure("RESTRICTED", "output-exists")


def same_entry(path, fd):
    return os.path.samestat(path.lstat(), os.fstat(fd))


def rename_exclusive(source_fd, source, target_fd, target, rename, flag):
    if rename(source_fd, os.fsencode(source), target_fd, os.fsencode(target), flag) != 0:
        error = ctypes.get_errno()
        if error in {errno.EEXIST, errno.ENOTEMPTY}:
            raise ImageFailure("RESTRICTED", "output-exists")
        if error in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV}:
            raise ImageFailure("UNSUPPORTED", "exclusive-publication-unavailable")
        raise OSError(error, "exclusive image publication")


def confirm_output_access(output, parent, parent_fd, image_info, observed):
    try:
        if same_entry(parent, parent_fd) and os.path.samestat(image_info, output.lstat()):
            with output_descriptor(os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW),
                                   observed) as fd:
                if (os.path.samestat(image_info, os.fstat(fd))
                        and os.path.samestat(output.parent.stat(), os.fstat(parent_fd))):
                    return
    except OSError as error:
        if error.errno in DENIED:
            raise
    raise ImageFailure("PARTIAL", "published-path-unconfirmed")


def require_directory_entry(parent_fd, name, directory_fd):
    entry = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if not os.path.samestat(entry, os.fstat(directory_fd)):
        raise OSError(errno.ESTALE, "directory entry changed")


def restore_staged_image(parent_fd, work_fd, name, image_fd, rename, flag, observed):
    try:
        require_directory_entry(work_fd, "image", image_fd)
        return True
    except FileNotFoundError:
        pass
    except OSError:
        observed["cleanup"] = "UNKNOWN"
        return False
    try:
        require_directory_entry(parent_fd, name, image_fd)
    except OSError:
        return False
    if rename(parent_fd, os.fsencode(name), work_fd, b"image", flag) != 0:
        if ctypes.get_errno() in {errno.EEXIST, errno.ENOTEMPTY}:
            observed["cleanup"] = "UNKNOWN"
        return False
    try:
        require_directory_entry(work_fd, "image", image_fd)
    except OSError:
        # Rename resolves the source by name. An unconfirmed entry is not ours to remove.
        observed["cleanup"] = "UNKNOWN"
        return False
    return True


def require_no_darwin_acl(fd):
    # Darwin extended ACLs can grant or deny access independently of the mode bits.
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        get_acl = libc.acl_get_fd_np
        free_acl = libc.acl_free
    except AttributeError:
        raise ImageFailure("UNSUPPORTED", "output-seal-unavailable") from None
    get_acl.argtypes = (ctypes.c_int, ctypes.c_int)
    get_acl.restype = ctypes.c_void_p
    free_acl.argtypes = (ctypes.c_void_p,)
    free_acl.restype = ctypes.c_int
    ctypes.set_errno(0)
    acl = get_acl(fd, 0x100)  # ACL_TYPE_EXTENDED
    if acl:
        free_acl(acl)
        raise ImageFailure("RESTRICTED", "output-acl")
    error = ctypes.get_errno()
    if error in DENIED:
        raise OSError(error, "output ACL lookup")
    if error != errno.ENOENT:  # Darwin reports an absent ACL as ENOENT.
        raise ImageFailure("UNSUPPORTED", "output-seal-unavailable")


def confirm_directory_sealed(directory_fd):
    if sys.platform == "darwin":
        require_no_darwin_acl(directory_fd)
    if not os.fstat(directory_fd).st_mode & 0o111:
        try:
            os.stat(".", dir_fd=directory_fd)
        except PermissionError:
            return
    raise ImageFailure("UNSUPPORTED", "output-seal-unavailable")


def seal_directory(directory_fd):
    # Keep owner write access for cross-parent rename and read access for listing entries.
    os.fchmod(directory_fd, 0o600)
    confirm_directory_sealed(directory_fd)


def confirm_runtime_files(directory):
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                yield from confirm_runtime_files(entry.path)
            else:
                fd = os.open(entry.path, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise ImageFailure("PARTIAL", "published-runtime-unconfirmed")
                finally:
                    os.close(fd)
                yield entry.path


def require_launcher_identity(matches, observed):
    if not matches:
        observed["cleanup"] = "UNKNOWN"
        raise ImageFailure("PARTIAL", "published-launcher-unconfirmed")


def launcher_inode(bin_fd):
    # Listing a sealed directory gives the entry's inode without child path lookup.
    with os.scandir(bin_fd) as entries:
        return next((entry.inode() for entry in entries if entry.name == "java"), None)


def confirm_published_launcher(launcher, staged_info, observed):
    try:
        with output_descriptor(os.open(launcher, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW),
                               observed) as fd:
            info = os.fstat(fd)
            require_launcher_identity(os.path.samestat(info, staged_info), observed)
            if not os.access(launcher, os.R_OK | os.X_OK):
                raise ImageFailure("RESTRICTED", "output-denied")
    except OSError as error:
        if error.errno in DENIED:
            raise
        raise ImageFailure("PARTIAL", "published-launcher-unconfirmed") from None


def confirm_output_contents(output, parent, parent_fd, image_fd, lib_fd, app_digest, observed, *,
                            staged_store=None):
    confirm_image_app_jar(output / "evidence/app.jar", app_digest)
    # Check the full paths used by Java, including paths through a parent alias.
    runtime_files = set()
    try:
        for location in dict.fromkeys((output.absolute(), parent / output.name)):
            runtime_files.update(confirm_runtime_files(location / "conf"))
            runtime_files.update(confirm_runtime_files(location / "lib"))
            if staged_store is None:
                require_output_available(location / "lib/modules", lib_fd)
        if staged_store is not None:
            confirm_published_module_store(output, parent, staged_store, observed)
    except OSError as error:
        if error.errno in DENIED:
            raise
        raise ImageFailure("PARTIAL", "published-runtime-unconfirmed") from None
    if not same_entry(parent, parent_fd) or not same_entry(output, image_fd):
        raise ImageFailure("PARTIAL", "published-path-unconfirmed")
    require_directory_entry(image_fd, "lib", lib_fd)
    return runtime_files


def confirm_published_module_store(output, parent, staged_info, observed):
    try:
        for location in dict.fromkeys((output.absolute(), parent / output.name)):
            fd = os.open(location / "lib/modules", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with output_descriptor(fd, observed):
                if not os.path.samestat(staged_info, os.fstat(fd)):
                    observed["cleanup"] = "UNKNOWN"
                    raise ImageFailure("PARTIAL", "published-runtime-unconfirmed")
                if not os.read(fd, 1):
                    raise ImageFailure("PARTIAL", "published-runtime-unconfirmed")
    except OSError as error:
        if error.errno in DENIED:
            raise
        raise ImageFailure("PARTIAL", "published-runtime-unconfirmed") from None


def open_image_lib(image_fd):
    try:
        return os.open("lib", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=image_fd)
    except (FileNotFoundError, NotADirectoryError):
        raise ImageFailure("UNSUPPORTED", "image-layout-unconfirmed") from None


def parked_launcher_present(work_fd, staged_info, observed):
    try:
        parked = os.stat("linked-java", dir_fd=work_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    require_launcher_identity(os.path.samestat(parked, staged_info), observed)
    return True


def confirm_launcher_ready(bin_path, bin_fd, work_fd, staged_info, observed):
    try:
        require_launcher_identity(parked_launcher_present(work_fd, staged_info, observed)
                                  and same_entry(bin_path, bin_fd), observed)
        if (not os.access(bin_path, os.X_OK)
                or not os.access("linked-java", os.R_OK | os.X_OK, dir_fd=work_fd)):
            raise ImageFailure("RESTRICTED", "output-denied")
    except OSError as error:
        if error.errno in DENIED:
            raise
        raise ImageFailure("PARTIAL", "published-launcher-unconfirmed") from None


def confirm_sealed_launcher(bin_path, bin_fd, launcher_fd, mode, observed):
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with output_descriptor(os.open(bin_path, flags), observed) as fd:
            directory = os.fstat(fd)
            require_launcher_identity(os.path.samestat(directory, os.fstat(bin_fd)), observed)
            confirm_directory_sealed(fd)
            if os.access(bin_path, os.X_OK):
                raise ImageFailure("UNSUPPORTED", "output-seal-unavailable")
            info = os.fstat(launcher_fd)
            require_launcher_identity(info.st_dev == directory.st_dev
                                      and launcher_inode(fd) == info.st_ino, observed)
            if info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != mode:
                raise ImageFailure("PARTIAL", "published-launcher-unconfirmed")
            if sys.platform == "darwin":
                require_no_darwin_acl(launcher_fd)
    except OSError as error:
        if error.errno in DENIED:
            raise
        raise ImageFailure("PARTIAL", "published-launcher-unconfirmed") from None


def confirm_rollback_launcher(image_fd, bin_fd, parked, staged_info, observed):
    require_directory_entry(image_fd, "bin", bin_fd)
    expected_inode = None if parked else staged_info.st_ino
    require_launcher_identity(launcher_inode(bin_fd) == expected_inode, observed)


def confirm_rollback_module_store(work_fd, image_fd, lib_fd, staged_store, installed, restored):
    entries = [(work_fd, "linked-modules", not installed)]
    if restored:
        require_directory_entry(image_fd, "lib", lib_fd)
        entries.append((lib_fd, "modules", installed))
    # Metadata still identifies the entry when opening its contents is denied.
    for parent_fd, name, expected in entries:
        try:
            entry = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            if not expected:
                continue
            raise
        if not expected or not os.path.samestat(entry, staged_store):
            raise OSError(errno.ESTALE, "module store entry changed")


def publish_image(output, parent, parent_fd, work_fd, rename, flag, app_digest, observed):
    require_output_available(output, parent_fd)
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with output_descriptor(
        os.open("image", directory_flags, dir_fd=work_fd), observed,
    ) as image_fd, output_descriptor(
        open_image_lib(image_fd), observed,
    ) as lib_fd, output_descriptor(
        os.open("bin", directory_flags, dir_fd=image_fd), observed,
    ) as bin_fd:
        # The staged launcher already read the linked module store, which contains the app.
        # Keep it private during final-path checks, even if rollback fails.
        try:
            staged_store = os.stat("modules", dir_fd=lib_fd, follow_symlinks=False)
            staged_launcher = os.stat("java", dir_fd=bin_fd, follow_symlinks=False)
            if not all(stat.S_ISREG(info.st_mode) for info in (staged_store, staged_launcher)):
                raise ImageFailure("UNSUPPORTED", "image-layout-unconfirmed")
        except FileNotFoundError:
            raise ImageFailure("UNSUPPORTED", "image-layout-unconfirmed") from None
        rename_exclusive(lib_fd, "modules", work_fd, "linked-modules", rename, flag)
        # Defer CLI interrupts until activation or recovery has been recorded.
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
        restoring_search = False
        store_installed = False
        bin_mode = None
        launcher = output / "bin/java"
        try:
            seal_directory(image_fd)
            observed["publication"] = "UNKNOWN"
            rename_exclusive(work_fd, "image", parent_fd, output.name, rename, flag)
            confirm_output_access(output, parent, parent_fd, os.fstat(image_fd), observed)
            restoring_search = True
            os.fchmod(image_fd, 0o700)
            confirm_published_launcher(launcher, staged_launcher, observed)
            staged_runtime_files = confirm_output_contents(
                output, parent, parent_fd, image_fd, lib_fd, app_digest, observed,
            )
            require_directory_entry(image_fd, "bin", bin_fd)
            rename_exclusive(bin_fd, "java", work_fd, "linked-java", rename, flag)
            confirm_launcher_ready(launcher.parent, bin_fd, work_fd, staged_launcher, observed)
            with output_descriptor(os.open("linked-java", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                           dir_fd=work_fd), observed) as launcher_fd:
                info = os.fstat(launcher_fd)
                require_launcher_identity(os.path.samestat(info, staged_launcher), observed)
                if info.st_nlink != 1:
                    raise ImageFailure("PARTIAL", "published-launcher-unconfirmed")
                mode = info.st_mode & 0o777
                if not mode & 0o100:
                    raise ImageFailure("RESTRICTED", "output-denied")
                os.fchmod(launcher_fd, mode & ~0o111)
                if (os.fstat(launcher_fd).st_mode & 0o111
                        or os.access("linked-java", os.X_OK, dir_fd=work_fd)):
                    raise ImageFailure("UNSUPPORTED", "output-seal-unavailable")
                # Install under the root seal, then transfer the traversal block to bin.
                seal_directory(image_fd)
                restoring_search = False
                rename_exclusive(work_fd, "linked-java", bin_fd, "java", rename, flag)
                # Keep the linked runtime gated independently of the launcher entry.
                bin_mode = stat.S_IMODE(os.fstat(bin_fd).st_mode)
                seal_directory(bin_fd)
                restoring_search = True
                os.fchmod(image_fd, 0o700)
                rename_exclusive(work_fd, "linked-modules", lib_fd, "modules", rename, flag)
                store_installed = True
                confirm_published_module_store(output, parent, staged_store, observed)
                # A readback can hold an earlier file open after the requested path changes.
                confirm_output_access(output, parent, parent_fd, os.fstat(image_fd), observed)
                runtime_files = confirm_output_contents(
                    output, parent, parent_fd, image_fd, lib_fd, app_digest, observed,
                    staged_store=staged_store,
                )
                if not staged_runtime_files.issubset(runtime_files):
                    raise ImageFailure("PARTIAL", "published-runtime-unconfirmed")
                confirm_sealed_launcher(launcher.parent, bin_fd, launcher_fd, mode & ~0o111, observed)
                os.fchmod(launcher_fd, mode)
                # Activation is the last permission change, on the verified directory.
                os.fchmod(bin_fd, bin_mode)
                observed["publication"] = "CONFIRMED"
        except (OSError, ImageFailure, subprocess.TimeoutExpired, KeyboardInterrupt):
            if observed["publication"] == "CONFIRMED":
                raise  # A descriptor close failed after activation.
            seal_unconfirmed = False
            if restoring_search:
                try:
                    seal_directory(image_fd)
                except (OSError, ImageFailure):
                    seal_unconfirmed = True
            restored = restore_staged_image(parent_fd, work_fd, output.name, image_fd, rename, flag, observed)
            if restored:
                observed["publication"] = "NOT_PUBLISHED"
            elif seal_unconfirmed:
                observed["seal"] = "UNKNOWN"
            if observed["cleanup"] == "PENDING":
                try:
                    # A failed rollback can leave the launcher in the work directory.
                    parked = parked_launcher_present(work_fd, staged_launcher, observed)
                    if restored:
                        os.fchmod(image_fd, 0o700)  # The image is back in the private stage.
                        confirm_rollback_launcher(image_fd, bin_fd, parked, staged_launcher, observed)
                    confirm_rollback_module_store(work_fd, image_fd, lib_fd, staged_store,
                                                  store_installed, restored)
                    if restored and bin_mode is not None:
                        os.fchmod(bin_fd, bin_mode)
                except (OSError, ImageFailure):
                    observed["cleanup"] = "UNKNOWN"
            raise
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)


def clear_directory(directory_fd, names):
    for name in names:
        entry = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if not stat.S_ISDIR(entry.st_mode):
            os.unlink(name, dir_fd=directory_fd)
            continue
        child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
        try:
            if not os.path.samestat(entry, os.fstat(child_fd)):
                raise OSError(errno.ESTALE, "directory entry changed")
            clear_directory(child_fd, os.listdir(child_fd))
            require_directory_entry(directory_fd, name, child_fd)
            os.rmdir(name, dir_fd=directory_fd)
        finally:
            os.close(child_fd)


def clean_work(work, work_fd, parent, parent_fd):
    try:
        if not same_entry(parent, parent_fd) or not same_entry(work, work_fd):
            return "UNKNOWN"
        names = os.listdir(work_fd)
        # Keep tree traversal tied to the directory that preparation opened.
        require_directory_entry(parent_fd, work.name, work_fd)
        clear_directory(work_fd, names)
        if not same_entry(parent, parent_fd):
            return "UNKNOWN"
        # The final name-based operation can remove only an empty directory.
        require_directory_entry(parent_fd, work.name, work_fd)
        os.rmdir(work.name, dir_fd=parent_fd)
        try:
            os.stat(work.name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            if same_entry(parent, parent_fd):
                return "REMOVED"
    except OSError:
        pass
    return "UNKNOWN"


def failure_result(error):
    if isinstance(error, ImageFailure):
        return {"status": error.status, "reason": error.reason}
    if isinstance(error, (KeyboardInterrupt, subprocess.TimeoutExpired)):
        reason = "interrupted" if isinstance(error, KeyboardInterrupt) else "tool-timeout"
        return {"status": "PARTIAL", "reason": reason}
    if isinstance(error, OSError) and error.errno in DENIED:
        return {"status": "RESTRICTED", "reason": "output-denied"}
    return {"status": "PARTIAL", "reason": "preparation-incomplete"}


def output_parent(output):
    if output.name in {"", ".."}:
        raise ImageFailure("RESTRICTED", "output-exists")
    absolute = output.absolute()
    # The Java launcher uses path lists and may follow symlinked ancestors.
    if os.pathsep in str(absolute):
        raise ImageFailure("UNSUPPORTED", "output-path-separator")
    try:
        parent = absolute.parent.resolve(strict=True)
    except RuntimeError:  # Path.resolve() can raise for symlink loops on Python 3.9.
        raise ImageFailure("PARTIAL", "preparation-incomplete") from None
    if os.pathsep in str(parent):
        raise ImageFailure("UNSUPPORTED", "output-path-separator")
    return parent


@contextmanager
def output_descriptor(fd, observed):
    completed = False
    try:
        yield fd
        completed = True
    finally:
        try:
            os.close(fd)
        except OSError:
            observed["descriptorClose"] = "UNKNOWN"
            if completed:
                raise ImageFailure("PARTIAL", "descriptor-close-unconfirmed") from None


def stage_and_publish(options, sdk, home, parent, parent_fd, rename, flag, observed):
    output = options.output
    require_output_available(output, parent_fd)
    work = parent / f".sdk-image-{secrets.token_hex(12)}"
    try:
        os.mkdir(work.name, 0o700, dir_fd=parent_fd)
        observed["cleanup"] = "PENDING"
    except KeyboardInterrupt:
        observed["cleanup"] = "UNKNOWN"
        raise
    with output_descriptor(os.open(work.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                   dir_fd=parent_fd), observed) as work_fd:
        try:
            if not same_entry(parent, parent_fd) or not same_entry(work, work_fd):
                raise ImageFailure("PARTIAL", "output-location-changed")
            app_digest = build_image(options, work, home, sdk)
            if not same_entry(parent, parent_fd) or not same_entry(work, work_fd):
                raise ImageFailure("PARTIAL", "output-location-changed")
            publish_image(output, parent, parent_fd, work_fd, rename, flag, app_digest, observed)
        except ToolStopUnconfirmed:
            # A still-running tool can use this private directory. Keep it out of publication.
            observed["cleanup"] = "UNKNOWN"
            raise
        finally:
            if observed["cleanup"] == "PENDING":
                observed["cleanup"] = clean_work(work, work_fd, parent, parent_fd)
        if observed["cleanup"] == "UNKNOWN":
            raise ImageFailure("PARTIAL", "cleanup-unconfirmed")
    return app_digest


def prepare(options):
    observed = {"publication": "NOT_PUBLISHED", "cleanup": "NOT_NEEDED"}
    try:
        sdk, digest = approved_sdk(options)
        if options.check_sdk:
            return {"status": "VERIFIED", "sdk": sdk_provenance(options.release_id, digest), **observed}
        module = options.main_module
        if (not module or module.startswith(("-", "@")) or module == SDK_MODULE
                or any(char.isspace() or char in ",/" for char in module)):
            raise ImageFailure("UNSUPPORTED", "invalid-entry-module")
        parent = output_parent(options.output)
        rename, flag = exclusive_rename()
        home = jdk_home(options.java_home)
        with output_descriptor(os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW),
                               observed) as parent_fd:
            app_digest = stage_and_publish(options, sdk, home, parent, parent_fd, rename, flag, observed)
        result = {
            "status": "PREPARED",
            "sdk": sdk_provenance(options.release_id, digest),
            "app": {"sha256": app_digest, "source": "entry-module-jar"},
        }
    except (OSError, KeyboardInterrupt, subprocess.TimeoutExpired, ImageFailure) as error:
        result = failure_result(error)
    if observed["cleanup"] == "PENDING":
        observed["cleanup"] = "UNKNOWN"
    return {**result, **observed}


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = PrivateArgumentParser(prog="python3 -E -S -B -m experiments.sdk_module_image.prepare",
                                   description=__doc__)
    parser.add_argument("--java-home", type=Path, help="JDK 21 home (or JDK21_HOME, then JAVA_HOME)")
    parser.add_argument("--sdk-jar", type=Path)
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--approved-release-id")
    parser.add_argument("--approved-sha256")
    parser.add_argument("--check-sdk", action="store_true", help="verify the SDK before compilation")
    parser.add_argument("--app-jar", type=Path, help="JAR that declares the entry module")
    parser.add_argument("--dependency-jar", action="append", type=Path, default=[])
    parser.add_argument("--main-module")
    parser.add_argument("--output", type=Path, help="new directory under an existing parent")
    options = parser.parse_args()
    if not options.check_sdk and not all((options.app_jar, options.main_module, options.output)):
        parser.error("--app-jar, --main-module and --output are required to prepare an image")
    signal.signal(signal.SIGTERM, interrupt)
    result = prepare(options)
    print(json.dumps(result))
    return 0 if result["status"] in {"VERIFIED", "PREPARED"} else 1


if __name__ == "__main__":
    sys.exit(main())
