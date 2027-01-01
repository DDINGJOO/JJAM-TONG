"""Run the documented, local-only SDK image workflow with actual JDK outputs."""

import ctypes
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import shutil
import subprocess
import sys
from tarfile import open as open_tar
import tempfile
import unittest
from urllib.parse import quote
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "jjamtong/sdk/java/evidence-contract"
# The merged producer immediately before this SDK gained its module descriptor.
LEGACY_REVISION = "ecf8ab548bcb568c41166eef8ee7a2e3ec74d4f7"
CLI = "experiments/sdk_module_image/prepare.py"
RECEIPT = "jjamtong/tools/build_inventory/sdk_artifact_receipt.py"
COMMAND = "experiments.sdk_module_image.prepare"
PYTHON_FLAGS = ("-E", "-S", "-B")
SDK_NAME = "evidence-contract.jar"
RELEASE = "synthetic/sdk:21"
LEGACY_RELEASE = "synthetic/sdk:legacy"
SBPL_PROBE = """
import ctypes
import os
import sys

for path in sys.argv[1:]:
    try:
        with open(path, 'rb'):
            pass
    except PermissionError:
        continue
    raise SystemExit('sandbox file read was allowed')

check = ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
check.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
for operation in (b'network-inbound', b'network-outbound'):
    if check(os.getpid(), operation, 0) != 1:
        raise SystemExit('sandbox network access was not denied')
print('ISOLATED')
"""


class SdkModuleImageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jdk = Path(os.environ["JDK21_HOME"]).resolve(strict=True)
        cls.jdk17 = Path(os.environ["JDK17_HOME"]).resolve(strict=True)
        temporary = tempfile.TemporaryDirectory(prefix="sdk-image-tests-", dir=os.environ["TMPDIR"])
        cls.addClassCleanup(temporary.cleanup)
        cls.work = Path(temporary.name).resolve()
        cls.env = {key: str(cls.work / key.lower()) for key in ("HOME", "TMPDIR", "PATH")}
        cls.env["LC_ALL"] = "C.UTF-8" if sys.platform == "linux" else "C"
        for directory in ("home", "tmpdir", "path"):
            (cls.work / directory).mkdir()
        cls.current = cls.build_sdk(cls.jdk, major=21)
        cls.automatic = cls.build_sdk(cls.jdk17, major=17, automatic=True)
        cls.approval = sha256(cls.current).hexdigest()
        if cls.automatic == cls.current:
            raise AssertionError("The explicit and automatic JARs must differ.")

    @classmethod
    def copy_historical_producer(cls, revision, producer):
        git = shutil.which("git")
        if git is None:
            raise AssertionError("Local Git is required to rebuild the pinned SDK producer.")
        tree = f"{revision}:{SDK.relative_to(ROOT).as_posix()}"
        archive = subprocess.run(
            [git, "--no-replace-objects", "archive", "--format=tar", tree, "build.py", "src"],
            cwd=ROOT, env={**cls.env, "GIT_NO_LAZY_FETCH": "1"},
            capture_output=True, timeout=30, check=True,
        )
        with open_tar(fileobj=BytesIO(archive.stdout), mode="r:") as files:
            for member in files:
                if member.isdir():
                    continue
                path = PurePosixPath(member.name)
                if (not member.isfile() or not path.parts or path.is_absolute() or ".." in path.parts
                        or not (path == PurePosixPath("build.py")
                                or (path.parts[0] == "src" and path.suffix == ".java"))):
                    raise AssertionError("Unexpected entry in the historical SDK producer.")
                target = producer.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with files.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)

    @classmethod
    def build_sdk(cls, jdk, *, major, revision=None, automatic=False):
        with tempfile.TemporaryDirectory(prefix="producer-", dir=cls.work) as temporary:
            producer = Path(temporary)
            if revision is None:
                for source in (SDK / "src").rglob("*.java"):
                    if automatic and source.name == "module-info.java":
                        continue
                    target = producer / source.relative_to(SDK)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
                shutil.copyfile(SDK / "build.py", producer / "build.py")
            else:
                cls.copy_historical_producer(revision, producer)
            result = subprocess.run(
                [sys.executable, *PYTHON_FLAGS, "build.py", "--java-home", str(jdk)],
                cwd=producer, env=cls.env, capture_output=True, text=True, timeout=60, check=True,
            )
            artifact = producer / "build" / SDK_NAME
            report = json.loads(artifact.with_name("verification.json").read_text(encoding="utf-8"))
            data = artifact.read_bytes()
            fingerprint = sha256(data).hexdigest()
            if (report["artifact_sha256"] != fingerprint or not report["javac"].startswith(f"javac {major}.")
                    or f"JAR {SDK_NAME} SHA256 {fingerprint}" not in result.stdout):
                raise AssertionError("Producer report must bind the real JDK and the JAR bytes.")
            with ZipFile(artifact) as archive:
                if ("module-info.class" in archive.namelist()) != (revision is None and not automatic):
                    raise AssertionError("Unexpected SDK descriptor in produced JAR.")
            return data

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="prepared-", dir=self.work)
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        for relative in (CLI, RECEIPT):
            target = self.project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        (self.project / "local modules").mkdir()
        self.sdk = self.project / "local modules" / SDK_NAME
        self.sdk.write_bytes(self.current)
        self.output = self.project / "dist #%" / "runtime"
        self.output.parent.mkdir()
        self.app = None
        self.module = None
        self.dependencies = []
        self.sandbox_command = []
        self.sandbox_env = {}

    def enforce_offline_policy(self, directory, jdk=None):
        # Allow content reads only from this phase's inputs and the OS/Python runtime.
        if sys.platform != "darwin":
            self.fail("The enforced isolation check requires macOS sandbox-exec.")
        root = directory.resolve()
        python = Path(sys.executable).resolve()
        os_roots = ("/System", "/usr/lib", "/usr/share/zoneinfo", "/private/etc", "/dev")
        allowed = [root, Path(sys.base_prefix).resolve(), *os_roots]
        executables = [root, Path(sys.base_prefix).resolve() / "Resources/Python.app"]
        denied = [ROOT / "README.md", self.jdk17 / "bin/java"]
        if jdk is None:
            denied.append(self.jdk / "bin/java")
        else:
            allowed.append(jdk)
            executables.append(jdk / "bin")
        cache = self.work / "synthetic-dependency-cache.jar"
        cache.write_bytes(b"synthetic cache outside the sandbox")
        denied.append(cache)
        for path in denied:
            with path.open("rb") as accessible:
                self.assertTrue(accessible.read(1))

        def subpaths(paths):
            return " ".join(f"(subpath {json.dumps(str(path), ensure_ascii=False)})" for path in paths)

        profile = (
            "(version 1) (deny default) (deny network*)"
            " (allow process-fork sysctl-read file-read-metadata)"
            f" (allow process-exec {subpaths(executables)} (literal {json.dumps(str(python))}))"
            f' (allow file-read* file-map-executable (literal "/") {subpaths(allowed)})'
            f' (allow file-write* (literal "/dev/null") {subpaths([root])})'
        )
        self.sandbox_command = ["/usr/bin/sandbox-exec", "-p", profile]
        self.sandbox_env = {key: str(root / key.lower()) for key in ("HOME", "TMPDIR", "PATH")}
        for path in self.sandbox_env.values():
            Path(path).mkdir()
        probe = self.run_local([python, "-B", "-c", SBPL_PROBE, *denied], cwd=root)
        if (probe.returncode, probe.stdout) != (0, "ISOLATED\n"):
            if "sandbox_apply: Operation not permitted" in probe.stderr:
                self.fail("macOS denied applying the required sandbox policy.")
            self.fail("Could not confirm that the macOS sandbox denies file and network access.")

    def run_local(self, command, *, cwd=None, env=None, timeout=150):
        return subprocess.run(
            [*self.sandbox_command, *map(str, command)], cwd=cwd or self.project,
            env={**(env or self.env), **self.sandbox_env},
            capture_output=True, text=True, timeout=timeout, check=False,
        )

    def java_tool(self, tool, *args, success=True):
        result = self.run_local([self.jdk / "bin" / tool, *args])
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def write_sources(self, directory, module, requires, package, class_name, body, *,
                      exported=False, directives=""):
        source = self.project / directory
        java = source / Path(*package.split(".")) / f"{class_name}.java"
        java.parent.mkdir(parents=True)
        exports = f"exports {package};" if exported else ""
        info = source / "module-info.java"
        info.write_text(f"module {module} {{ requires {requires}; {exports} {directives} }}\n",
                        encoding="utf-8")
        java.write_text(f"package {package};\n{body}\n", encoding="utf-8")
        return info, java

    def package_module(self, artifact, sources, module_path, main=None):
        classes = artifact.with_suffix(".classes")
        artifact.parent.mkdir(parents=True, exist_ok=True)
        self.java_tool("javac", "-Xlint:all", "-Werror", "--module-path",
                       os.pathsep.join(map(str, module_path)), "-d", classes, *sources)
        entry = ["--main-class", main] if main else []
        self.java_tool("jar", "--create", "--file", artifact, *entry, "-C", classes, ".")
        shutil.rmtree(classes)
        for source in sources:
            source.unlink()

    def compile_app(self, *, split=False, directives=""):
        self.assert_sdk_checked(self.approval)
        package = "river.flow" if split else "demo.station"
        self.module = "river.launch" if split else "station.dispatch"
        main = f"{package}.Entry"
        imports = """
import io.jjamtong.evidence.BuildIdentity;
import java.io.IOException;
import java.nio.file.Path;
"""
        identify = """
        var jar = Path.of(System.getProperty("java.home"), "evidence", "app.jar");
        var identity = BuildIdentity.fromArtifact("synthetic/project", "revision-a",
                "build-a", "%s", jar);
        var evidence = identity.repository() + "|" + identity.revision() + "|" + identity.build()
                + "|" + identity.module() + "|" + identity.artifactSha256()
                + "|" + BuildIdentity.class.getModule().getName();
""" % self.module
        if split:
            lib = self.project / "components/relocated lib/bridge-binary.jar"
            reader = imports + """
public final class IdentityReader {
    private IdentityReader() {}

    public static String read() throws IOException {
""" + identify + """
        return evidence;
    }
}
"""
            sources = self.write_sources("lib/component/src", "ridge.bridge", "evidence.contract",
                                         "ridge.consumer", "IdentityReader", reader, exported=True)
            self.package_module(lib, sources, [self.sdk])
            self.dependencies = [lib]
            entry_imports = """
import java.io.IOException;
import ridge.consumer.IdentityReader;
"""
            entry_reader, read_call = "", "IdentityReader.read()"
            requires, layout = "ridge.bridge", "launch/alternative/tree"
        else:
            entry_imports = imports
            entry_reader = """
    private static String read() throws IOException {
""" + identify + """
        return evidence;
    }
"""
            read_call = "read()"
            requires, layout = "evidence.contract", "src"
        entry = entry_imports + """
public class Entry {
""" + entry_reader + """
    public static void main(String[] args) {
        try {
            System.out.println(%s);
        } catch (IOException deniedOrMissing) {
            System.err.println("status=UNKNOWN reason=app-artifact-unreadable");
            System.exit(1);
        }
    }
}
""" % read_call
        self.app = self.project / "targets/packed application.jar"
        sources = self.write_sources(layout, self.module, requires, package, "Entry", entry,
                                     directives=directives)
        self.package_module(self.app, sources, [self.sdk, *self.dependencies], main)
        return sha256(self.app.read_bytes()).hexdigest()

    def prepare(self, *, pin=..., approval=RELEASE, release=RELEASE, sdk=..., java_home=...,
                env=None, output=None, main_module=None, check_sdk=False, fault=None, timeout=150):
        command = [sys.executable, *PYTHON_FLAGS]
        if fault is None:
            command.extend(("-m", COMMAND))
        else:
            command.extend(("-c", f"import runpy\nrunpy.run_path({str(fault)!r})\n"
                                  f"runpy.run_module({COMMAND!r}, run_name='__main__', alter_sys=True)"))
        command.extend(("--release-id", release))
        if check_sdk:
            command.append("--check-sdk")
        else:
            command.extend(("--app-jar", self.app or "absent-app.jar",
                            "--main-module", main_module or self.module or "station.dispatch",
                            "--output", output or self.output))
        options = {"--approved-release-id": approval,
                   "--approved-sha256": self.approval.upper() if pin is ... else pin,
                   "--sdk-jar": self.sdk if sdk is ... else sdk,
                   "--java-home": self.jdk if java_home is ... else java_home}
        for flag, value in options.items():
            if value is not None:
                command.extend((flag, value))
        for dependency in self.dependencies:
            command.extend(("--dependency-jar", dependency))
        result = self.run_local(command, env=env, timeout=timeout)
        self.assertEqual(result.stderr, "")
        self.assertNotIn(str(self.work), result.stdout)
        self.assertNotIn(str(ROOT), result.stdout)
        self.assertNotIn(release, result.stdout)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        return result.returncode, json.loads(result.stdout)

    def sdk_provenance(self, pin, release=RELEASE):
        return {"module": "evidence.contract", "sha256": pin, "source": "approved-sdk-jar",
                "releaseIdSha256": sha256(release.encode()).hexdigest()}

    def assert_sdk_checked(self, pin, *, release=RELEASE, env=None):
        result = self.prepare(check_sdk=True, pin=pin.upper(), release=release, approval=release, env=env)
        self.assertEqual(result, (0, {
            "status": "VERIFIED", "publication": "NOT_PUBLISHED", "cleanup": "NOT_NEEDED",
            "sdk": self.sdk_provenance(pin, release),
        }))

    def assert_prepared(self, result, app_digest):
        self.assertEqual(result, (0, {
            "status": "PREPARED", "publication": "CONFIRMED", "cleanup": "REMOVED",
            "sdk": self.sdk_provenance(self.approval),
            "app": {"sha256": app_digest, "source": "entry-module-jar"},
        }))
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def assert_failure(self, result, status, reason, *, cleanup="NOT_NEEDED", publication="NOT_PUBLISHED"):
        self.assertEqual(result, (1, {
            "status": status, "reason": reason, "publication": publication, "cleanup": cleanup,
        }))

    def test_single_module_runs_with_image_java_and_original_app_jar_digest(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(output=self.output.relative_to(self.project)), app_digest)
        self.assert_bundled_execution(app_digest)

    def test_split_module_runs_with_relocated_dependency_and_same_provenance(self):
        app_digest = self.compile_app(split=True)
        self.assert_prepared(self.prepare(), app_digest)
        before = self.output.stat()
        self.assert_failure(self.prepare(), "RESTRICTED", "output-exists")
        self.assertTrue(os.path.samestat(before, self.output.stat()))
        self.assert_bundled_execution(app_digest)

    def test_published_launcher_runs_from_korean_parent_and_basename(self):
        app_digest = self.compile_app()
        self.output = self.project / "배포 #％" / "실행 이미지"
        self.output.parent.mkdir()
        self.assert_prepared(self.prepare(), app_digest)
        self.assert_image_execution(self.output, app_digest)

    def test_overlong_runtime_file_path_preserves_previous_image(self):
        app_digest = self.compile_app()
        path_limit = os.pathconf(self.project, "PC_PATH_MAX")
        name_limit = os.pathconf(self.project, "PC_NAME_MAX")
        security_file = "conf/security/java.security"
        output_size = path_limit - len(os.fsencode("/" + security_file))
        parent_size = output_size - name_limit - 1
        parent = self.project
        while len(os.fsencode(parent)) < parent_size:
            remaining = parent_size - len(os.fsencode(parent))
            step = min(name_limit + 1, remaining)
            if remaining - step == 1:
                step -= 1
            parent /= "p" * (step - 1)
            parent.mkdir()

        # Only the candidate should exercise the filesystem path limit.
        candidate = parent / ("r" * name_limit)
        self.assertEqual(len(os.fsencode(candidate / security_file)), path_limit)
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        self.assert_image_execution(self.output, app_digest)

        self.assert_failure(self.prepare(output=candidate), "PARTIAL", "published-runtime-unconfirmed",
                            cleanup="REMOVED")
        self.assertEqual(list(parent.iterdir()), [])
        self.assertTrue(os.path.samestat(previous, self.output.stat()))
        self.assert_image_execution(self.output, app_digest)

    def test_real_and_symlinked_output_parents_publish_the_same_provenance(self):
        app_digest = self.compile_app()
        parent = self.output.parent
        alias = self.project / "release images"
        alias.symlink_to(parent, target_is_directory=True)
        for index, location in enumerate((parent, alias)):
            with self.subTest(through_symlink=location == alias):
                output = location / self.output.name
                self.assert_prepared(self.prepare(output=output), app_digest)
                self.assert_image_execution(output, app_digest)
                previous = output.stat()
                self.assert_failure(self.prepare(output=alias / self.output.name), "RESTRICTED", "output-exists")
                self.assertTrue(os.path.samestat(previous, output.stat()))
                self.output.rename(self.project / f"published-{index}")

    def test_case_variant_link_sources_confirm_the_same_staged_jars(self):
        app_digest = self.compile_app()
        parent = self.output.parent
        alternate = parent.with_name(parent.name.upper())
        jdk = self.jdk
        if not alternate.exists():
            # On case-sensitive filesystems, give the real link locations a case-variant alias.
            alternate.symlink_to(parent, target_is_directory=True)
            jdk = self.jdk_with_jlink(
                '"$real_jlink" "$@" >link.log || exit $?\n'
                f"/usr/bin/sed 's@/{quote(parent.name)}/@/{quote(alternate.name)}/@g' link.log\n"
            )
        self.assertTrue(parent.samefile(alternate))
        self.assert_prepared(self.prepare(output=alternate / self.output.name, java_home=jdk), app_digest)
        self.assert_image_execution(self.output, app_digest)

    def test_retargeted_output_parent_during_link_does_not_publish(self):
        self.compile_app()
        alias = self.project / "published images"
        alias.symlink_to(self.output.parent, target_is_directory=True)
        replacement = self.project / "other images"
        replacement.mkdir()
        previous = replacement / "previous-image"
        previous.mkdir()
        alias_arg, replacement_arg = (shlex.quote(str(path)) for path in (alias, replacement))
        jdk = self.jdk_with_jlink(
            f'"$real_jlink" "$@" || exit $?\n/bin/rm {alias_arg} && /bin/ln -s {replacement_arg} {alias_arg}\n'
        )
        self.assert_failure(self.prepare(output=alias / self.output.name, java_home=jdk),
                            "PARTIAL", "output-location-changed", cleanup="REMOVED")
        self.assertEqual(alias.resolve(strict=True), replacement)
        self.assertEqual(list(self.output.parent.iterdir()), [])
        self.assertEqual(list(replacement.iterdir()), [previous])

    def test_retargeted_output_parent_during_final_readback_rolls_back(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        fault = self.write_fault("""
import os
from pathlib import Path

real_open = os.open
output = Path(os.environ['TEST_OUTPUT'])
alias = Path(os.environ['TEST_ALIAS'])
replacement = Path(os.environ['TEST_REPLACEMENT'])

def retarget_after_open(path, flags, *args, **kwargs):
    fd = real_open(path, flags, *args, **kwargs)
    if Path(path) == output / 'lib/modules':
        # The readback holds the original file open, but the requested path changes.
        assert (alias / output.name / 'lib/modules').is_file()
        assert not os.access(output / 'bin', os.X_OK)
        os.replace(replacement, alias)
    return fd

os.open = retarget_after_open
""")
        for searchable, status, reason in ((True, "PARTIAL", "published-path-unconfirmed"),
                                           (False, "RESTRICTED", "output-denied")):
            with self.subTest(searchable=searchable):
                candidate = self.output.with_name(f"candidate-{searchable}")
                alternate = self.project / f"alternate-{searchable}"
                foreign = alternate / candidate.name
                foreign.mkdir(parents=True)
                marker = foreign / "keep"
                marker.touch()
                alias = self.project / f"requested-{searchable}"
                alias.symlink_to(candidate.parent, target_is_directory=True)
                replacement = alias.with_suffix(".replacement")
                replacement.symlink_to(alternate, target_is_directory=True)
                env = {**self.env, "TEST_OUTPUT": str(candidate), "TEST_ALIAS": str(alias),
                       "TEST_REPLACEMENT": str(replacement)}
                if not searchable:
                    alternate.chmod(0)
                try:
                    result = self.prepare(output=alias / candidate.name, env=env, fault=fault)
                    self.assertEqual(alias.readlink(), alternate)
                    if not searchable:
                        with self.assertRaises(PermissionError):
                            (alias / candidate.name).stat()
                finally:
                    alternate.chmod(0o700)
                self.assert_failure(result, status, reason, cleanup="REMOVED")
                self.assertEqual(list(candidate.parent.iterdir()), [self.output])
                self.assertEqual(list(foreign.iterdir()), [marker])
                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)

    def test_failed_readback_after_launcher_restore_rolls_back_or_keeps_launcher_inert(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        gate = self.project / "alias gate"
        gate.mkdir()
        alias = gate / "requested images"
        alias.symlink_to(self.output.parent, target_is_directory=True)
        fault = self.write_fault("""
import ctypes
import errno
import os
from pathlib import Path
import sys

real_cdll, real_fchmod = ctypes.CDLL, os.fchmod
gate = Path(os.environ['TEST_ALIAS_GATE'])
candidate = Path(os.environ['TEST_REAL_CANDIDATE'])
replacement = Path(os.environ['TEST_REPLACEMENT_LAUNCHER'])
replacement_bin = replacement.with_name('replacement-bin')
case = os.environ['TEST_CASE']
deny_recovery = os.environ['TEST_DENY_RECOVERY'] == '1'
activated = False

def wrap_rename(name, *args, **kwargs):
    libc = real_cdll(name, *args, **kwargs)
    if name is None:
        symbol = 'renameatx_np' if sys.platform == 'darwin' else 'renameat2'
        rename = getattr(libc, symbol)
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int

        def rename_then_deny(source_fd, source, target_fd, target, flag):
            global activated
            if deny_recovery and activated and source == os.fsencode(candidate.name) and target == b'image':
                ctypes.set_errno(errno.EACCES)
                return -1
            result = rename(source_fd, source, target_fd, target, flag)
            if result == 0 and source == b'linked-java' and target == b'java':
                assert not os.access(candidate, os.X_OK)
                assert os.access('java', os.R_OK, dir_fd=target_fd)
                assert not os.access('java', os.X_OK, dir_fd=target_fd)
                if replacement.exists():
                    assert os.access(replacement, os.X_OK)
                    os.rename('java', 'original-java', src_dir_fd=target_fd, dst_dir_fd=target_fd)
                    os.rename(replacement, 'java', dst_dir_fd=target_fd)
                elif not replacement_bin.exists():
                    gate.chmod(0)
                activated = True
            if result == 0 and source == b'linked-modules' and replacement_bin.exists():
                (candidate / 'bin').rename(candidate / 'original-bin')
                replacement_bin.rename(candidate / 'bin')
                if case == 'replaced-bin-readback-denied':
                    gate.chmod(0)
            return result

        setattr(libc, symbol, rename_then_deny)
    return libc

def deny_reseal(fd, mode):
    if (deny_recovery and activated and mode == 0o600
            and os.path.samestat(os.fstat(fd), candidate.stat())):
        raise PermissionError(errno.EACCES, 'injected denial of reseal')
    real_fchmod(fd, mode)

ctypes.CDLL, os.fchmod = wrap_rename, deny_reseal
""")
        replacement = self.project / "replacement-java"
        replacement_bin = self.project / "replacement-bin"
        for case in ("denied", "replaced-launcher", "denied-rollback", "replaced-launcher-denied-rollback",
                     "replaced-bin", "replaced-bin-readback-denied"):
            with self.subTest(case=case):
                deny_recovery = case.endswith("rollback")
                replace_launcher = case.startswith("replaced-launcher")
                replace_bin = case.startswith("replaced-bin")
                disputed = replace_launcher or replace_bin
                candidate = self.output.with_name(f"candidate-after-restore-{case}")
                existing = set(candidate.parent.iterdir())
                requested = alias / candidate.name
                env = {**self.env, "TEST_ALIAS_GATE": str(gate), "TEST_REAL_CANDIDATE": str(candidate),
                       "TEST_CASE": case, "TEST_DENY_RECOVERY": str(int(deny_recovery)),
                       "TEST_REPLACEMENT_LAUNCHER": str(replacement)}
                if replace_launcher:
                    shutil.copy2(self.output / "bin/java", replacement)
                    foreign = replacement.stat()
                if replace_bin:
                    replacement_bin.mkdir()
                    (replacement_bin / "marker").write_bytes(b"keep")
                    replacement_bin.chmod(0o600)
                    foreign = replacement_bin.stat()
                try:
                    result = self.prepare(output=requested, env=env, fault=fault)
                    if replace_launcher:
                        self.assertFalse(replacement.exists())
                    if replace_bin:
                        self.assertFalse(replacement_bin.exists())
                    if case.endswith("readback-denied") or not disputed:
                        with self.assertRaises(PermissionError):
                            (requested / "bin/java").stat()
                finally:
                    gate.chmod(0o700)

                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)
                if replace_launcher or case == "replaced-bin":
                    expected = ("PARTIAL", "published-launcher-unconfirmed")
                else:
                    expected = ("RESTRICTED", "output-denied")
                cleanup = "UNKNOWN" if disputed else "REMOVED"
                added = set(candidate.parent.iterdir()) - existing
                if deny_recovery:
                    self.assertEqual(result, (1, {
                        "status": expected[0], "reason": expected[1], "publication": "UNKNOWN",
                        "cleanup": cleanup, "seal": "UNKNOWN",
                    }))
                    self.assertIn(candidate, added)
                    added.remove(candidate)
                    self.assertTrue((candidate / "lib/modules").is_file())
                    if replace_launcher:
                        self.assertIn("original-java", os.listdir(candidate / "bin"))
                    with self.assertRaises(PermissionError):
                        self.run_local([candidate / "bin/java", "-m", self.module])
                else:
                    self.assert_failure(result, *expected, cleanup=cleanup)
                    self.assertFalse(candidate.exists())
                self.assertTrue(existing.issubset(candidate.parent.iterdir()))
                if disputed:
                    stage, = added
                    self.assertTrue(stage.name.startswith(".sdk-image-"))
                    if not deny_recovery:
                        image = stage / "image"
                        image.chmod(0o700)  # Inspect the preserved fixture after rollback.
                        bin_dir = image / "bin"
                        if replace_bin:
                            self.assertTrue(os.path.samestat(foreign, bin_dir.stat()))
                            bin_dir.chmod(0o700)
                            self.assertEqual((bin_dir / "marker").read_bytes(), b"keep")
                        else:
                            bin_dir.chmod(0o700)
                            launcher = bin_dir / "java"
                            self.assertTrue(os.path.samestat(foreign, launcher.stat()))
                            self.assertEqual(launcher.read_bytes(), (self.output / "bin/java").read_bytes())
                else:
                    self.assertFalse(added)

    def test_activation_is_commit_point_when_readback_and_recovery_are_denied(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        fault = self.write_fault("""
import ctypes
import errno
from functools import partial
import os
from pathlib import Path
import sys

real_cdll, real_fchmod, real_open = ctypes.CDLL, os.fchmod, os.open
candidate = Path(os.environ['TEST_CANDIDATE'])
replacement = Path(os.environ['TEST_REPLACEMENT_LAUNCHER'])
case = os.environ['TEST_CASE']
store_reachable = False
install_attempted = False
activated = False

def deny_readback(path, flags, *args, **kwargs):
    global store_reachable
    if Path(path) == candidate / 'lib/modules' and not store_reachable:
        assert not os.access(candidate / 'bin', os.X_OK)
        store_reachable = True
    if ((Path(path) == candidate and store_reachable and case == 'readback-denied')
            or (Path(path) == candidate / 'bin' and store_reachable and case == 'final-readback-denied')
            or (Path(path) in (candidate, candidate / 'bin')
                and activated and case == 'post-commit-readback-denied')):
        raise PermissionError(errno.EACCES, 'injected denial of final readback')
    return real_open(path, flags, *args, **kwargs)

def wrap_rename(name, *args, **kwargs):
    libc = real_cdll(name, *args, **kwargs)
    if name is None:
        symbol = 'renameatx_np' if sys.platform == 'darwin' else 'renameat2'
        rename = getattr(libc, symbol)
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int

        def rename_then_deny(source_fd, source, target_fd, target, flag):
            global install_attempted
            installing_launcher = source == b'linked-java' and target == b'java'
            rolling_back_image = source == os.fsencode(candidate.name) and target == b'image'
            if installing_launcher:
                install_attempted = True
                if case in ('replaced-launcher', 'replaced-parked-launcher'):
                    parked = next(candidate.parent.glob('.sdk-image-*/linked-java'))
                    os.replace(replacement, parked)
            if ((install_attempted and rolling_back_image)
                    or (installing_launcher and case in ('activation-denied', 'replaced-parked-launcher'))):
                ctypes.set_errno(errno.EACCES)
                return -1
            result = rename(source_fd, source, target_fd, target, flag)
            if result == 0 and installing_launcher and case != 'replaced-launcher':
                assert not os.access(candidate / "bin/java", os.X_OK)
            return result

        setattr(libc, symbol, rename_then_deny)
    return libc

def deny_reseal(fd, mode):
    global activated
    if store_reachable and mode & 0o111 and os.path.samestat(os.fstat(fd), (candidate / "bin").stat()):
        if case == "permission-denied":
            raise PermissionError(errno.EACCES, "injected activation failure")
        activated = True
    if install_attempted and mode == 0o600 and os.path.samestat(os.fstat(fd), candidate.stat()):
        raise PermissionError(errno.EACCES, 'injected denial of reseal')
    real_fchmod(fd, mode)

ctypes.CDLL, os.fchmod, os.open = wrap_rename, deny_reseal, partial(deny_readback)
""")
        replacement = self.project / "replacement-java"
        for case in ("readback-denied", "replaced-launcher", "activation-denied", "replaced-parked-launcher",
                     "permission-denied", "final-readback-denied", "post-commit-readback-denied"):
            with self.subTest(case=case):
                candidate = self.output.with_name(f"candidate-{case}")
                existing = set(self.output.parent.iterdir())
                env = {**self.env, "TEST_CANDIDATE": str(candidate), "TEST_CASE": case,
                       "TEST_REPLACEMENT_LAUNCHER": str(replacement)}
                disputed = case.startswith("replaced-")
                if disputed:
                    shutil.copy2(self.output / "bin/java", replacement)
                    foreign = replacement.stat()
                result = self.prepare(output=candidate, env=env, fault=fault)
                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)
                added = set(self.output.parent.iterdir()) - existing
                self.assertIn(candidate, added)
                added.remove(candidate)
                self.assertTrue(existing.issubset(self.output.parent.iterdir()))
                if disputed:
                    self.assertFalse(replacement.exists())
                    stage, = added
                    self.assertTrue(stage.name.startswith(".sdk-image-"))
                else:
                    self.assertFalse(added)
                if case == "replaced-parked-launcher":
                    parked = stage / "linked-java"
                    self.assertTrue(os.path.samestat(foreign, parked.stat()))
                    self.assertEqual(parked.read_bytes(), (self.output / "bin/java").read_bytes())
                if case in ("activation-denied", "replaced-parked-launcher"):
                    self.assertFalse(os.access(candidate, os.X_OK))
                else:
                    self.assertTrue((candidate / "lib/modules").is_file())
                if case == "post-commit-readback-denied":
                    self.assert_image_execution(candidate, app_digest)
                    self.assertEqual(result, (0, {
                        "status": "PREPARED", "publication": "CONFIRMED", "cleanup": "REMOVED",
                        "sdk": self.sdk_provenance(self.approval),
                        "app": {"sha256": app_digest, "source": "entry-module-jar"},
                    }))
                else:
                    if case == "replaced-launcher":
                        status, reason = "PARTIAL", "published-launcher-unconfirmed"
                    else:
                        status, reason = "RESTRICTED", "output-denied"
                    self.assertFalse(os.access(candidate / "bin/java", os.X_OK))
                    with self.assertRaises(PermissionError):
                        self.run_local([candidate / "bin/java", "-m", self.module])
                    expected = {
                        "status": status, "reason": reason, "publication": "UNKNOWN",
                        "cleanup": "UNKNOWN" if disputed else "REMOVED",
                    }
                    if case not in ("activation-denied", "replaced-parked-launcher"):
                        expected["seal"] = "UNKNOWN"
                    self.assertEqual(result, (1, expected))

    def test_runtime_files_are_rechecked_after_installing_inactive_launcher(self):
        app_digest = self.compile_app(split=True)
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        fault = self.write_fault("""
import ctypes
import errno
import os
from pathlib import Path
import sys

real_cdll, real_fchmod = ctypes.CDLL, os.fchmod
candidate = Path(os.environ['TEST_CANDIDATE'])
target = candidate / os.environ['TEST_RUNTIME_FILE']
deny_recovery = os.environ['TEST_DENY_RECOVERY'] == '1'
remove_file = os.environ['TEST_REMOVE_FILE'] == '1'
installed = False

def wrap_rename(name, *args, **kwargs):
    libc = real_cdll(name, *args, **kwargs)
    if name is None:
        symbol = 'renameatx_np' if sys.platform == 'darwin' else 'renameat2'
        rename = getattr(libc, symbol)
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int

        def rename_then_change_file(source_fd, source, target_fd, target_name, flag):
            global installed
            if (deny_recovery and installed
                    and source == os.fsencode(candidate.name) and target_name == b'image'):
                ctypes.set_errno(errno.EACCES)
                return -1
            result = rename(source_fd, source, target_fd, target_name, flag)
            if result == 0 and source == b'linked-modules' and target_name == b'modules':
                assert 'java' in os.listdir(candidate / 'bin')
                assert not os.access(candidate / 'bin', os.X_OK)
                assert os.access(target, os.R_OK)
                if remove_file:
                    target.unlink()
                else:
                    target.chmod(0)
                    assert not os.access(target, os.R_OK)
                installed = True
            return result

        setattr(libc, symbol, rename_then_change_file)
    return libc

def deny_reseal(fd, mode):
    if deny_recovery and installed and mode == 0o600:
        raise PermissionError(errno.EACCES, 'injected denial of reseal')
    real_fchmod(fd, mode)

ctypes.CDLL, os.fchmod = wrap_rename, deny_reseal
""")
        cases = [("evidence/app.jar", "RESTRICTED", "image-app-jar-denied", False),
                 ("lib/modules", "RESTRICTED", "output-denied", False),
                 ("lib/jvm.cfg", "RESTRICTED", "output-denied", False),
                 ("lib/jvm.cfg", "PARTIAL", "published-runtime-unconfirmed", True)]
        for index, (relative, status, reason, remove_file) in enumerate(cases):
            for deny_recovery in (False, True):
                with self.subTest(file=relative, remove_file=remove_file, deny_recovery=deny_recovery):
                    candidate = self.output.with_name(f"candidate-runtime-{index}-{deny_recovery}")
                    existing = list(self.output.parent.iterdir())
                    env = {**self.env, "TEST_CANDIDATE": str(candidate), "TEST_RUNTIME_FILE": relative,
                           "TEST_DENY_RECOVERY": str(int(deny_recovery)),
                           "TEST_REMOVE_FILE": str(int(remove_file))}
                    result = self.prepare(output=candidate, env=env, fault=fault)
                    self.assertTrue(os.path.samestat(previous, self.output.stat()))
                    self.assert_image_execution(self.output, app_digest)
                    if deny_recovery:
                        self.assertEqual(result, (1, {
                            "status": status, "reason": reason, "publication": "UNKNOWN",
                            "cleanup": "REMOVED", "seal": "UNKNOWN",
                        }))
                        self.assertCountEqual(self.output.parent.iterdir(), [*existing, candidate])
                        if remove_file:
                            self.assertFalse((candidate / relative).exists())
                        else:
                            self.assertFalse(os.access(candidate / relative, os.R_OK))
                            (candidate / relative).chmod(0o600)
                        launcher = candidate / "bin/java"
                        self.assertIn("java", os.listdir(candidate / "bin"))
                        self.assertFalse(os.access(launcher, os.X_OK))
                        with self.assertRaises(PermissionError):
                            self.run_local([launcher, "-m", self.module])
                    else:
                        self.assert_failure(result, status, reason, cleanup="REMOVED")
                        self.assertCountEqual(self.output.parent.iterdir(), existing)

    def test_replaced_module_store_is_preserved_after_rollback(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        fault = self.write_fault("""
import os
from pathlib import Path

real_open = os.open
target = Path(os.environ['TEST_MODULE_STORE'])
replacement = Path(os.environ['TEST_REPLACEMENT_STORE'])
replace_at = int(os.environ['TEST_STORE_READBACK'])
replace_lib = os.environ['TEST_REPLACE_LIB'] == '1'
readbacks = 0

def replace_on_readback(path, flags, *args, **kwargs):
    global readbacks
    if Path(path) == target and flags & os.O_NOFOLLOW:
        readbacks += 1
        if readbacks == replace_at:
            assert not os.access(target.parents[1] / 'bin', os.X_OK)
            entry = target.parent if replace_lib else target
            entry.rename(entry.with_name('original-' + entry.name))
            replacement.rename(entry)
    return real_open(path, flags, *args, **kwargs)

os.open = replace_on_readback
""")
        for readback, denied, replace_lib in (
            (1, False, False), (2, False, False), (1, True, False), (1, True, True),
        ):
            with self.subTest(readback=readback, denied=denied, replace_lib=replace_lib):
                candidate = self.output.with_name(f"candidate-store-{readback}-{denied}-{replace_lib}")
                existing = set(candidate.parent.iterdir())
                replacement = self.project / "replacement-store"
                if replace_lib:
                    replacement.mkdir()
                payload = replacement / "modules" if replace_lib else replacement
                contents = b"preserve this replacement module store"
                payload.write_bytes(contents)
                foreign = replacement.stat()
                if denied:
                    payload.chmod(0)
                env = {**self.env, "TEST_MODULE_STORE": str(candidate / "lib/modules"),
                       "TEST_REPLACEMENT_STORE": str(replacement), "TEST_STORE_READBACK": str(readback),
                       "TEST_REPLACE_LIB": str(int(replace_lib))}
                result = self.prepare(output=candidate, env=env, fault=fault)
                expected = (("RESTRICTED", "output-denied") if denied
                            else ("PARTIAL", "published-runtime-unconfirmed"))
                self.assert_failure(result, *expected, cleanup="UNKNOWN")
                self.assertFalse(candidate.exists())
                self.assertFalse(replacement.exists())
                stage, = set(candidate.parent.iterdir()) - existing
                image = stage / "image"
                if not denied:
                    self.assertFalse(os.access(image, os.X_OK))
                image.chmod(0o700)  # Inspect the preserved fixture after rollback.
                self.assertFalse(os.access(image / "bin", os.X_OK))
                restored = image / "lib/modules"
                entry = restored.parent if replace_lib else restored
                self.assertTrue(os.path.samestat(foreign, entry.stat()))
                if denied:
                    with self.assertRaises(PermissionError):
                        restored.read_bytes()
                    restored.chmod(0o600)
                self.assertEqual(restored.read_bytes(), contents)
                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)

    def test_path_separator_in_output_parent_or_basename_prevents_publication(self):
        self.compile_app()
        special = self.project / "dist:alternate"
        canonical_parent = special / "images"
        canonical_parent.mkdir(parents=True)
        alias = self.project / "alias"
        alias.symlink_to(special, target_is_directory=True)
        old = canonical_parent / "previous"
        old.mkdir()
        (old / "keep").touch()
        for output in (self.output.with_name("runtime:alternate"), canonical_parent / "runtime",
                       alias / "images" / "runtime"):
            with self.subTest(output=output.name, parent=output.parent.name):
                self.assert_failure(self.prepare(output=output), "UNSUPPORTED", "output-path-separator")
        self.assertEqual(list(self.output.parent.iterdir()), [])
        self.assertEqual(list(canonical_parent.iterdir()), [old])
        self.assertTrue((old / "keep").is_file())

    # Run these explicitly on a macOS host that can apply a sandbox profile.
    def isolated_single_module(self):
        self.enforce_offline_policy(self.project, jdk=self.jdk)
        self.test_single_module_runs_with_image_java_and_original_app_jar_digest()

    def isolated_split_modules(self):
        self.enforce_offline_policy(self.project, jdk=self.jdk)
        self.test_split_module_runs_with_relocated_dependency_and_same_provenance()

    def assert_bundled_execution(self, app_digest):
        # Move only the finished image, remove the preparation inputs, and keep PATH empty.
        prepare_digest = sha256((self.project / CLI).read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(prefix="execution-", dir=self.work) as temporary:
            runtime = Path(temporary)
            image = self.output.rename(runtime / "transferred")
            shutil.rmtree(self.project)
            app = image / "evidence/app.jar"
            self.assertEqual(sha256(app.read_bytes()).hexdigest(), app_digest)
            if self.sandbox_command:
                self.enforce_offline_policy(runtime)
            terminal = self.assert_image_execution(image, app_digest)
            app.chmod(0)
            try:
                self.assert_unreadable_app(image, "app JAR read denied")
            finally:
                app.chmod(0o600)
            app.unlink()
            self.assert_unreadable_app(image, "app JAR missing")
        mode = "isolated" if self.sandbox_command else "local"
        test_digest = sha256(Path(__file__).read_bytes()).hexdigest()
        print(f"{mode} module={self.module} prepare_sha256={prepare_digest} "
              f"test_sha256={test_digest} app_sha256={app_digest}\n{terminal}", flush=True)

    def assert_unreadable_app(self, image, case):
        result = self.run_local([image / "bin/java", "-m", self.module], cwd=image.parent)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, "", "status=UNKNOWN reason=app-artifact-unreadable\n"), case)

    def assert_image_execution(self, image, app_digest):
        result = self.run_local([image / "bin/java", "-m", self.module], cwd=image.parent)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout,
                         f"synthetic/project|revision-a|build-a|{self.module}|{app_digest}|evidence.contract\n")
        return result.stdout.rstrip("\n")

    def test_automatic_jar_is_approved_but_rejected_by_real_jlink_and_runs_on_classpath(self):
        self.check_automatic(self.automatic, "current-sources-without-module-descriptor")

    def historical_automatic_jar(self):
        legacy = self.build_sdk(self.jdk17, major=17, revision=LEGACY_REVISION)
        self.check_automatic(legacy, LEGACY_REVISION)

    def check_automatic(self, automatic, producer):
        self.compile_app()
        self.sdk.write_bytes(automatic)
        legacy_pin = sha256(automatic).hexdigest()
        self.assert_failure(self.prepare(), "MISMATCH", "sha256-mismatch")
        self.assert_sdk_checked(legacy_pin, release=LEGACY_RELEASE)
        rejected = self.prepare(pin=legacy_pin, release=LEGACY_RELEASE, approval=LEGACY_RELEASE)
        self.assert_failure(rejected, "UNSUPPORTED", "sdk-automatic-module", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

        source = self.project / "ClasspathCheck.java"
        source.write_text("""
import io.jjamtong.evidence.ArtifactDigests;
import io.jjamtong.evidence.BuildIdentity;
import java.nio.file.Path;
public class ClasspathCheck {
    public static void main(String[] args) throws Exception {
        var jar = Path.of(args[0]);
        System.out.println(new BuildIdentity("repo", "rev", "build", "app",
                ArtifactDigests.sha256(jar)).artifactSha256());
        System.out.println(BuildIdentity.class.getModule().isNamed());
    }
}
""", encoding="utf-8")
        classes = self.project / "classpath-classes"
        for sdk, pin in ((automatic, legacy_pin), (self.current, self.approval)):
            with self.subTest(pin=pin):
                self.sdk.write_bytes(sdk)
                self.java_tool("javac", "-Xlint:all", "-Werror", "-cp", self.sdk, "-d", classes, source)
                result = self.java_tool("java", "-cp", os.pathsep.join(map(str, (self.sdk, classes))),
                                        "ClasspathCheck", self.sdk)
                self.assertEqual(result.stdout, f"{pin}\nfalse\n")
        print(f"automatic producer={producer} sdk_sha256={legacy_pin}", flush=True)

    def test_documented_cli_ignores_ambient_regular_packages(self):
        env = {**self.env, "HOME": str(self.project)}
        user_site = self.run_local([sys.executable, *PYTHON_FLAGS, "-c",
                                    "import site\nprint(site.getusersitepackages())"], env=env)
        self.assertEqual(user_site.returncode, 0)
        ambient = self.project / "ambient"
        cases = (("experiments", ambient, {**env, "PYTHONPATH": str(ambient)}),
                 ("jjamtong", Path(user_site.stdout.strip()), env))
        for name, location, command_env in cases:
            with self.subTest(package=name):
                self.assertTrue(location.is_relative_to(self.project))
                initializer = location / name / "__init__.py"
                initializer.parent.mkdir(parents=True)
                initializer.write_text("raise AssertionError('ambient package loaded')\n", encoding="utf-8")
                probe = self.run_local(
                    [sys.executable, "-B", "-c", "from importlib.util import find_spec\n"
                     "import sys\nprint(find_spec(sys.argv[1]).origin)", name], env=command_env,
                )
                self.assertEqual((probe.returncode, probe.stdout), (0, f"{initializer}\n"))
                self.assert_sdk_checked(self.approval, env=command_env)
                self.assert_failure(self.prepare(check_sdk=True, env=command_env, pin="f" * 64),
                                    "MISMATCH", "sha256-mismatch")

    def test_missing_or_mismatched_receipt_never_creates_output(self):
        for options, status, reason in (
            ({"pin": None}, "UNKNOWN", "approval-missing"),
            ({"approval": None}, "UNKNOWN", "approval-missing"),
            ({"sdk": None}, "UNKNOWN", "sdk-jar-missing"),
            ({"sdk": self.sdk.with_name("missing.jar")}, "UNKNOWN", "sdk-jar-missing"),
            ({"pin": "x"}, "UNKNOWN", "invalid-approved-sha256"),
            ({"release": "different"}, "MISMATCH", "release-id-mismatch"),
            ({"pin": "f" * 64}, "MISMATCH", "sha256-mismatch"),
        ):
            with self.subTest(reason=reason):
                self.assert_failure(self.prepare(check_sdk=True, **options), status, reason)
                self.assert_failure(self.prepare(**options), status, reason)
                self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_denied_sdk_read_preserves_existing_destination_and_leaves_new_name_absent(self):
        self.output.mkdir()
        existing = self.output / "keep"
        existing.write_text("previous", encoding="utf-8")
        self.sdk.chmod(0)
        self.addCleanup(self.sdk.chmod, 0o600)
        for output in (self.output, self.output.with_name("other")):
            self.assert_failure(self.prepare(output=output), "RESTRICTED", "sdk-jar-denied")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertEqual(existing.read_text(encoding="utf-8"), "previous")

    def test_denied_app_read_cleans_stage(self):
        self.compile_app()
        self.app.chmod(0)
        self.addCleanup(self.app.chmod, 0o600)
        self.assert_failure(self.prepare(), "RESTRICTED", "app-jar-denied", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_denied_bundled_app_jar_read_prevents_publication_and_preserves_prior_image(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        jdk = self.jdk_with_jlink(
            '"$real_jlink" "$@" || exit $?\n'
            "/bin/chmod 000 modules/app.jar || exit $?\n"
            "if /bin/cat modules/app.jar >/dev/null 2>&1; then exit 9; fi\n"
        )
        next_image = self.output.with_name("next-image")
        self.assert_failure(self.prepare(java_home=jdk, output=next_image),
                            "RESTRICTED", "image-app-jar-denied", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertTrue(os.path.samestat(previous, self.output.stat()))
        self.assert_image_execution(self.output, app_digest)
        self.assertEqual(sha256(self.app.read_bytes()).hexdigest(), app_digest)

    def test_denial_at_unseal_rolls_back_or_leaves_the_new_image_sealed(self):
        app_digest = self.compile_app(split=True)
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        fault = self.write_fault("""
import errno
from functools import partial
import os
from pathlib import Path

real_fchmod, real_stat, real_open = os.fchmod, os.stat, os.open
output = Path(os.environ['TEST_PUBLISHED_OUTPUT'])
target = os.environ['TEST_DENY_TARGET']
deny_recovery = os.environ['TEST_DENY_RECOVERY'] == '1'
deny_reseal = os.environ['TEST_DENY_RESEAL'] == '1'
denied = False
readback_denied = False

def deny_at_unseal(fd, mode):
    global denied
    before = os.fstat(fd)
    if mode == 0o600 and readback_denied:
        raise PermissionError(errno.EACCES, 'injected denial of reseal')
    real_fchmod(fd, mode)
    if mode == 0o700 and not before.st_mode & 0o111 and not denied:
        assert os.path.samestat(real_stat(output), before)
        if not deny_reseal:
            path = (next(output.parent.glob('.sdk-image-*/linked-modules'))
                    if target == 'lib/modules' else output / target)
            path.chmod(0)
        denied = True

def deny_readback(path, flags, *args, **kwargs):
    global readback_denied
    if denied and deny_reseal and Path(path) == output / target:
        readback_denied = True
        raise PermissionError(errno.EACCES, 'injected denial of final file readback')
    return real_open(path, flags, *args, **kwargs)

def deny_recovery_lookup(path, *args, **kwargs):
    if denied and deny_recovery and kwargs.get('dir_fd') is not None and path == output.name:
        raise PermissionError(errno.EACCES, 'injected denial of recovery lookup')
    return real_stat(path, *args, **kwargs)

os.fchmod, os.stat, os.open = deny_at_unseal, partial(deny_recovery_lookup), partial(deny_readback)
""")
        for target, reason, deny_recovery, deny_reseal in (
            ("evidence/app.jar", "image-app-jar-denied", False, False),
            ("bin/java", "output-denied", False, False),
            ("lib/jvm.cfg", "output-denied", False, False),
            ("lib/modules", "output-denied", False, False),
            ("evidence/app.jar", "image-app-jar-denied", True, False),
            ("evidence/app.jar", "image-app-jar-denied", True, True),
            ("lib/modules", "output-denied", True, True),
        ):
            candidate = self.output.with_name(
                f"새 후보 #% {Path(target).name} {deny_recovery} {deny_reseal}"
            )
            with self.subTest(target=target, deny_recovery=deny_recovery, deny_reseal=deny_reseal):
                existing = list(candidate.parent.iterdir())
                env = {**self.env, "TEST_PUBLISHED_OUTPUT": str(candidate), "TEST_DENY_TARGET": target,
                       "TEST_DENY_RECOVERY": str(int(deny_recovery)),
                       "TEST_DENY_RESEAL": str(int(deny_reseal))}
                result = self.prepare(output=candidate, env=env, fault=fault)
                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)
                if deny_reseal:
                    self.assertCountEqual(candidate.parent.iterdir(), [*existing, candidate])
                    # The injected readback denial applies only to the preparation process.
                    if target == "lib/modules":
                        self.assertTrue((candidate / target).is_file())
                        with self.assertRaises(PermissionError):
                            self.run_local([candidate / "bin/java", "-m", self.module])
                    else:
                        self.assertEqual(sha256((candidate / target).read_bytes()).hexdigest(), app_digest)
                        self.assertFalse((candidate / "lib/modules").exists())
                        launched = self.run_local([candidate / "bin/java", "-m", self.module])
                        self.assertNotEqual(launched.returncode, 0)
                        self.assertNotIn(app_digest, launched.stdout)
                    self.assertEqual(result, (1, {
                        "status": "RESTRICTED", "reason": reason, "publication": "UNKNOWN",
                        "cleanup": "REMOVED", "seal": "UNKNOWN",
                    }))
                elif deny_recovery:
                    self.assert_failure(result, "RESTRICTED", reason, cleanup="REMOVED",
                                        publication="UNKNOWN")
                    self.assertCountEqual(candidate.parent.iterdir(), [*existing, candidate])
                    self.assertEqual(candidate.stat().st_mode & 0o111, 0)
                    with self.assertRaises(PermissionError):
                        self.run_local([candidate / "bin/java", "-m", self.module])
                else:
                    self.assert_failure(result, "RESTRICTED", reason, cleanup="REMOVED")
                    self.assertCountEqual(candidate.parent.iterdir(), existing)

    def test_changed_bundled_app_jar_bytes_prevent_publication(self):
        self.compile_app()
        jdk = self.jdk_with_jlink(
            '"$real_jlink" "$@" || exit $?\n'
            "printf changed >> modules/app.jar\n"
        )
        self.assert_failure(self.prepare(java_home=jdk), "PARTIAL", "image-app-jar-sha256-mismatch",
                            cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_denied_output_write_preserves_existing_image(self):
        self.compile_app()
        old = self.output.with_name("old-image")
        old.mkdir()
        keep = old / "keep"
        keep.write_text("previous", encoding="utf-8")
        self.addCleanup(self.output.parent.chmod, 0o700)
        self.output.parent.chmod(0o100)
        self.assert_failure(self.prepare(), "RESTRICTED", "output-denied")
        self.output.parent.chmod(0o500)
        self.assert_failure(self.prepare(), "RESTRICTED", "output-denied")
        self.assert_failure(self.prepare(output=old), "RESTRICTED", "output-exists")
        self.assertEqual(list(self.output.parent.iterdir()), [old])
        self.assertEqual(keep.read_text(encoding="utf-8"), "previous")

    def test_missing_dependency_does_not_publish_image(self):
        self.compile_app(split=True)
        self.dependencies[0].unlink()
        self.assert_failure(self.prepare(), "UNKNOWN", "dependency-jar-missing", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_service_provider_omitted_by_jlink_is_rejected_after_relocation(self):
        self.assert_sdk_checked(self.approval)
        self.module = "parcel.launch"
        self.app = self.project / "entry/artifacts/application.jar"
        entry = self.write_sources(
            "entry/src", self.module, "evidence.contract", "parcel.entry", "Entry", """
import io.jjamtong.evidence.BuildIdentity;
import java.nio.file.Path;
import java.util.ServiceLoader;

public final class Entry {
    private Entry() {}
    public interface Reader {
        String label();
    }
    public static void main(String[] args) throws Exception {
        var reader = ServiceLoader.load(Reader.class).findFirst().orElseThrow();
        var identity = BuildIdentity.fromArtifact("synthetic/project", "revision-a", "build-a",
                "parcel.launch", Path.of(args[0]));
        System.out.println(reader.label() + "|" + identity.artifactSha256());
    }
}
""", exported=True, directives="uses parcel.entry.Entry.Reader;",
        )
        self.package_module(self.app, entry, [self.sdk], "parcel.entry.Entry")
        provider = self.project / "components/deeply nested/reader.jar"
        sources = self.write_sources(
            "components/provider", "dispatch.reader", self.module, "dispatch.reader", "LocalReader", """
public final class LocalReader implements parcel.entry.Entry.Reader {
    public String label() {
        return "local-provider";
    }
}
""", directives="provides parcel.entry.Entry.Reader with dispatch.reader.LocalReader;",
        )
        self.package_module(provider, sources, [self.sdk, self.app])
        relocated = self.project / "artifacts/application.jar"
        relocated.parent.mkdir()
        app_digest = sha256(self.app.read_bytes()).hexdigest()
        for index, jar in enumerate((provider, relocated)):
            with self.subTest(artifact=jar.name):
                if jar == relocated:
                    provider.rename(jar)
                self.dependencies = [jar]
                full_jdk = self.java_tool("java", "--module-path",
                                          os.pathsep.join(map(str, (self.app, self.sdk, jar))),
                                          "-m", self.module, self.app)
                self.assertEqual((full_jdk.stdout, full_jdk.stderr), (f"local-provider|{app_digest}\n", ""))
                output = self.output.with_name(f"attempt-{index}")
                self.assert_failure(self.prepare(output=output), "UNSUPPORTED",
                                    "dependency-module-not-linked", cleanup="REMOVED")
                self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_entry_jar_cannot_claim_another_module(self):
        self.compile_app()
        self.assert_failure(self.prepare(main_module="java.base"), "UNSUPPORTED", "app-module-unconfirmed",
                            cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_jdk_jmod_cannot_shadow_approved_sdk(self):
        self.compile_app()
        home = self.project / "jdk-with-extra-module"
        home.mkdir()
        (home / "bin").symlink_to(self.jdk / "bin", target_is_directory=True)
        jmods = home / "jmods"
        jmods.mkdir()
        for original in (self.jdk / "jmods").glob("*.jmod"):
            (jmods / original.name).symlink_to(original)
        source = self.project / "stale-source"
        java = source / "io/jjamtong/evidence/BuildIdentity.java"
        java.parent.mkdir(parents=True)
        descriptor = source / "module-info.java"
        descriptor.write_text("module evidence.contract { exports io.jjamtong.evidence; }\n", encoding="utf-8")
        java.write_text("""
package io.jjamtong.evidence;
public record BuildIdentity(String repository, String revision, String build,
                            String module, String artifactSha256) {}
""", encoding="utf-8")
        classes = self.project / "stale-classes"
        self.java_tool("javac", "-Xlint:all", "-Werror", "-d", classes, descriptor, java)
        self.java_tool("jmod", "create", "--class-path", classes, jmods / "renamed-extra.jmod")

        # The original ordered search would link the extra JMOD and still list the SDK name.
        unbound = self.project / "unbound-image"
        self.java_tool("jlink", "--module-path", os.pathsep.join(map(str, (jmods, self.sdk, self.app))),
                       "--add-modules", self.module, "--output", unbound)
        result = self.run_local([unbound / "bin/java", "-m", self.module])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("NoSuchMethodError", result.stderr)
        self.assertIn("BuildIdentity.fromArtifact", result.stderr)

        self.assert_sdk_checked(self.approval)
        self.assert_failure(self.prepare(java_home=home), "UNSUPPORTED", "duplicate-module", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_dependency_jar_cannot_duplicate_entry_module_under_a_different_name(self):
        self.compile_app(split=True)
        duplicate = self.project / "another-location.jar"
        shutil.copyfile(self.app, duplicate)
        self.dependencies.append(duplicate)
        self.assert_failure(self.prepare(), "UNSUPPORTED", "duplicate-module", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_usage_errors_never_echo_paths_or_release_ids(self):
        approval = "synthetic/private-approved-release"
        cases = {"extra": [self.sdk, RELEASE], "missing-value": ["--check-sdk", "--sdk-jar"],
                 "incomplete-image-command": ["--app-jar", self.sdk]}
        for case, tail in cases.items():
            with self.subTest(case=case):
                result = self.run_local([sys.executable, *PYTHON_FLAGS, "-m", COMMAND, "--release-id", RELEASE,
                                         "--approved-release-id", approval, *tail])
                self.assertEqual((result.returncode, result.stdout), (2, ""))
                for private in (str(self.sdk), str(ROOT), str(self.work), RELEASE, approval):
                    self.assertNotIn(private, result.stdout + result.stderr)
                self.assertIn("usage:", result.stderr)
                self.assertIn("invalid arguments", result.stderr)

    def test_implicit_jdk_search_moves_past_a_denied_java_base_to_a_runnable_jdk(self):
        app_digest = self.compile_app()
        bad = self.project / "denied-jdk"
        (bad / "jmods").mkdir(parents=True)
        base = bad / "jmods/java.base.jmod"
        base.write_bytes(b"JM")
        base.chmod(0)
        self.addCleanup(base.chmod, 0o600)
        env = {**self.env, "JDK21_HOME": str(bad), "JAVA_HOME": str(self.jdk)}
        self.assert_prepared(self.prepare(java_home=None, env=env), app_digest)
        self.assert_failure(self.prepare(java_home=bad), "RESTRICTED", "jdk-denied")

    def test_explicit_jdk_with_fifo_java_base_preserves_previous_image(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        bad = self.project / "fifo-jdk"
        (bad / "jmods").mkdir(parents=True)
        os.mkfifo(bad / "jmods/java.base.jmod")
        env = {**self.env, "JAVA_HOME": str(self.jdk)}

        result = self.prepare(java_home=bad, env=env, output=self.output.with_name("next"), timeout=12)
        self.assert_failure(result, "UNSUPPORTED", "jdk-21-unavailable")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertTrue(os.path.samestat(previous, self.output.stat()))
        self.assert_image_execution(self.output, app_digest)

    def test_implicit_jdk_search_moves_past_a_symlink_to_fifo_java_base(self):
        app_digest = self.compile_app(split=True)
        bad = self.project / "linked fifo jdk"
        (bad / "jmods").mkdir(parents=True)
        fifo = self.project / "pipe"
        os.mkfifo(fifo)
        (bad / "jmods/java.base.jmod").symlink_to(fifo)
        env = {**self.env, "JDK21_HOME": str(bad), "JAVA_HOME": str(self.jdk)}

        self.assert_prepared(self.prepare(java_home=None, env=env, timeout=30), app_digest)
        self.assert_image_execution(self.output, app_digest)

    def test_denied_jmod_listing_reports_jdk_denied_and_preserves_previous_image(self):
        app_digest = self.compile_app()
        home = self.project / "local-jdk"
        jmods = home / "jmods"
        jmods.mkdir(parents=True)
        (home / "bin").symlink_to(self.jdk / "bin", target_is_directory=True)
        for original in (self.jdk / "jmods").glob("*.jmod"):
            (jmods / original.name).symlink_to(original)
        self.assert_prepared(self.prepare(java_home=home), app_digest)
        previous = self.output.stat()

        self.addCleanup(jmods.chmod, 0o700)
        jmods.chmod(0o100)
        with (jmods / "java.base.jmod").open("rb") as base:
            self.assertEqual(base.read(2), b"JM")
        with self.assertRaises(PermissionError):
            list(jmods.iterdir())
        self.assert_failure(self.prepare(java_home=home, output=self.output.with_name("next-image")),
                            "RESTRICTED", "jdk-denied", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertTrue(os.path.samestat(previous, self.output.stat()))
        self.assert_image_execution(self.output, app_digest)

    def test_denied_required_jmod_read_preserves_previous_image(self):
        app_digest = self.compile_app(directives="requires java.logging;")
        home = self.project / "private-jdk"
        jmods = home / "jmods"
        jmods.mkdir(parents=True)
        (home / "bin").symlink_to(self.jdk / "bin", target_is_directory=True)
        required = jmods / "java.logging.jmod"
        for original in (self.jdk / "jmods").glob("*.jmod"):
            target = jmods / original.name
            if target == required:
                shutil.copyfile(original, target)
            else:
                target.symlink_to(original)

        self.assert_prepared(self.prepare(java_home=home), app_digest)
        previous = self.output.stat()
        linked = self.run_local([self.output / "bin/java", "--list-modules"])
        self.assertEqual((linked.returncode, linked.stderr), (0, ""))
        self.assertIn("java.logging", [line.partition("@")[0] for line in linked.stdout.splitlines()])
        self.addCleanup(required.chmod, 0o600)
        required.chmod(0)
        with self.assertRaises(PermissionError):
            required.read_bytes()

        self.assert_failure(self.prepare(java_home=home, output=self.output.with_name("next-image")),
                            "RESTRICTED", "jdk-denied", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertTrue(os.path.samestat(previous, self.output.stat()))
        self.assert_image_execution(self.output, app_digest)

    def test_implicit_jdk_search_moves_past_broken_launcher(self):
        app_digest = self.compile_app()
        bad = self.jdk_with_jlink("exit 9\n")
        (bad / "bin/java").unlink()
        self.write_executable(bad / "bin/java", "#!/bin/sh\nexit 9\n")
        env = {**self.env, "JDK21_HOME": str(bad), "JAVA_HOME": str(self.jdk)}
        self.assert_prepared(self.prepare(java_home=None, env=env), app_digest)

    def test_jdk_probe_timeout_preserves_previous_image(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        slow = self.slow_jdk()
        env = {**self.env, "JDK21_HOME": str(slow), "JAVA_HOME": str(self.project / "missing")}
        for explicit in (slow, None):
            with self.subTest(explicit=explicit is not None):
                result = self.prepare(java_home=explicit, env=env, output=self.output.with_name("next"))
                self.assert_failure(result, "PARTIAL", "tool-timeout")
                self.assertEqual(list(self.output.parent.iterdir()), [self.output])
                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)

    def test_jdk_probe_timeout_survives_denied_process_termination(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        slow = self.slow_jdk()
        env, fault = self.deny_probe_termination(slow)
        for explicit in (slow, None):
            with self.subTest(explicit=explicit is not None):
                result = self.prepare(java_home=explicit, output=self.output.with_name("next"),
                                      env=env, fault=fault)
                self.assert_failure(result, "PARTIAL", "tool-timeout")
                self.assertEqual(list(self.output.parent.iterdir()), [self.output])
                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)

    def deny_probe_termination(self, home):
        fault = self.write_fault("""
import errno
import os
import subprocess

kill = subprocess.Popen.kill

def deny_probe_kill(process):
    if str(process.args[0]) == os.environ['TEST_SLOW_LAUNCHER']:
        raise PermissionError(errno.EPERM, 'termination denied')
    return kill(process)

subprocess.Popen.kill = deny_probe_kill
""")
        env = {**self.env, "TEST_SLOW_LAUNCHER": str(home / "bin/java"),
               "JDK21_HOME": str(home), "JAVA_HOME": str(self.jdk)}
        return env, fault

    def test_implicit_jdk_search_moves_past_a_launcher_that_times_out(self):
        app_digest = self.compile_app()
        bad = self.slow_jdk(exits_when_reader_closes=True)
        env = {**self.env, "JDK21_HOME": str(bad), "JAVA_HOME": str(self.jdk)}
        self.assert_prepared(self.prepare(java_home=None, env=env), app_digest)
        self.assertTrue((bad / "probe-started").is_file())
        self.assert_image_execution(self.output, app_digest)

    def test_implicit_jdk_search_resumes_after_denied_termination_when_launcher_exits(self):
        app_digest = self.compile_app()
        bad = self.slow_jdk(exits_when_reader_closes=True)
        env, fault = self.deny_probe_termination(bad)
        self.assert_prepared(self.prepare(java_home=None, env=env, fault=fault), app_digest)
        self.assertTrue((bad / "probe-exited").is_file())
        self.assert_image_execution(self.output, app_digest)

    def slow_jdk(self, *, exits_when_reader_closes=False):
        home = self.jdk_with_jlink("exit 9\n")
        java = home / "bin/java"
        java.unlink()
        command = "exec /bin/sleep 15"
        if exits_when_reader_closes:
            probe = """
import os
from pathlib import Path
import signal
import time

signal.alarm(60)
Path("probe-started").touch()
try:
    while True:
        os.write(1, b".")
        time.sleep(0.02)
except BrokenPipeError:
    Path("probe-exited").touch()
"""
            command = f"exec {shlex.quote(sys.executable)} -E -S -B -c {shlex.quote(probe)}"
        self.write_executable(java, f"#!/bin/sh\n{command}\n")
        return home

    def jdk_with_jlink(self, script):
        home = self.project / "wrapped JDK"
        bin_dir = home / "bin"
        bin_dir.mkdir(parents=True)
        (home / "jmods").symlink_to(self.jdk / "jmods", target_is_directory=True)
        for tool in ("java", "jmod"):
            (bin_dir / tool).symlink_to(self.jdk / "bin" / tool)
        real_jlink = shlex.quote(str(self.jdk / "bin/jlink"))
        self.write_executable(bin_dir / "jlink",
                              f'#!/bin/sh\nif [ "$1" = --version ]; then exec {real_jlink} "$@"; fi\n'
                              f'real_jlink={real_jlink}\n{script}')
        return home

    @staticmethod
    def write_executable(path, text):
        path.write_text(text, encoding="utf-8")
        path.chmod(0o700)

    def test_interrupted_link_discards_only_its_own_stage_and_has_no_success(self):
        self.compile_app()
        old = self.output.with_name("prior")
        old.mkdir()
        (old / "keep").touch()
        # The linker receives SIGTERM without signaling another process in the sandbox.
        jdk = self.jdk_with_jlink('/bin/mkdir image || exit $?\nkill -TERM "$$"\nexit 5\n')
        self.assert_failure(self.prepare(java_home=jdk), "PARTIAL", "interrupted", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [old])
        self.assertTrue((old / "keep").is_file())

    def test_interrupted_link_reports_staging_descriptor_close_failure_separately(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        candidate = self.output.with_name("next-image")
        jdk = self.jdk_with_jlink('"$real_jlink" "$@" || exit $?\nkill -TERM "$$"\nexit 5\n')
        fault = self.write_fault("""
import errno
from functools import partial
import os

real_open, real_close = os.open, os.close
work_fd = None

def track_work(path, flags, *args, **kwargs):
    global work_fd
    fd = real_open(path, flags, *args, **kwargs)
    if flags & os.O_DIRECTORY and os.fspath(path).startswith('.sdk-image-'):
        work_fd = fd
    return fd

def fail_close(fd):
    global work_fd
    real_close(fd)
    if fd == work_fd:
        work_fd = None
        raise OSError(errno.EIO, 'injected descriptor close failure')

os.open, os.close = partial(track_work), fail_close
""")
        self.assertEqual(self.prepare(java_home=jdk, output=candidate, fault=fault), (1, {
            "status": "PARTIAL", "reason": "interrupted", "descriptorClose": "UNKNOWN",
            "publication": "NOT_PUBLISHED", "cleanup": "REMOVED",
        }))
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertTrue(os.path.samestat(previous, self.output.stat()))
        self.assert_image_execution(self.output, app_digest)

    def test_interrupted_dependency_probe_preserves_previous_image(self):
        app_digest = self.compile_app(split=True)
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        home = self.jdk_with_jlink('exec "$real_jlink" "$@"\n')
        java = home / "bin/java"
        java.unlink()
        real_java = shlex.quote(str(self.jdk / "bin/java"))
        self.write_executable(
            java, '#!/bin/sh\nif [ "$1" = --module-path ] && [ "$3" = --list-modules ]; then\n'
            '    kill -s "$TEST_INTERRUPT" "$$"\n    exit 5\nfi\n'
            f'exec {real_java} "$@"\n',
        )
        for signame in ("INT", "TERM"):
            with self.subTest(signal=signame):
                env = {**self.env, "TEST_INTERRUPT": signame}
                self.assert_failure(self.prepare(java_home=home, output=self.output.with_name("next-image"),
                                                 env=env), "PARTIAL", "interrupted", cleanup="REMOVED")
                self.assertEqual(list(self.output.parent.iterdir()), [self.output])
                self.assertTrue(os.path.samestat(previous, self.output.stat()))
                self.assert_image_execution(self.output, app_digest)

    def test_real_link_failure_after_jars_were_identified_is_partial(self):
        self.compile_app(split=True)
        self.dependencies.clear()
        self.assert_failure(self.prepare(), "PARTIAL", "link-incomplete", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_linked_module_names_without_the_staged_sources_do_not_prove_preparation(self):
        self.compile_app()
        jdk = self.jdk_with_jlink(
            '"$real_jlink" "$@" >link.log || exit $?\n'
            "/bin/cp modules/evidence-contract.jar modules/other.jar || exit $?\n"
            "/usr/bin/sed 's@/modules/evidence-contract.jar$@/modules/other.jar@' link.log\n"
        )
        self.assert_failure(self.prepare(java_home=jdk), "PARTIAL", "linked-module-source-unconfirmed",
                            cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_linked_dependency_name_with_another_jar_source_prevents_publication(self):
        self.compile_app(split=True)
        jdk = self.jdk_with_jlink(
            '"$real_jlink" "$@" >link.log || exit $?\n'
            "/bin/cp modules/dependency-0.jar modules/other.jar || exit $?\n"
            "/usr/bin/sed 's@/modules/dependency-0.jar$@/modules/other.jar@' link.log\n"
        )
        self.assert_failure(self.prepare(java_home=jdk), "PARTIAL", "linked-module-source-unconfirmed",
                            cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_competing_empty_destination_is_preserved_at_publication(self):
        self.compile_app()
        dest = shlex.quote(str(self.output))
        jdk = self.jdk_with_jlink(f'"$real_jlink" "$@" || exit $?\n/bin/mkdir {dest}\n')
        self.assert_failure(self.prepare(java_home=jdk), "RESTRICTED", "output-exists", cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertEqual(list(self.output.iterdir()), [])

    def test_native_rename_does_not_replace_destination_created_after_lookup(self):
        self.compile_app()
        fault = self.write_fault("""
import os
from pathlib import Path

real_lstat = Path.lstat
output = Path(os.environ['TEST_PUBLISHED_OUTPUT'])
absent_checks = 0

def create_after_lookup(path):
    global absent_checks
    try:
        return real_lstat(path)
    except FileNotFoundError:
        if path == output:
            absent_checks += 1
            if absent_checks == 2:
                path.mkdir()
        raise

Path.lstat = create_after_lookup
""")
        env = {**self.env, "TEST_PUBLISHED_OUTPUT": str(self.output)}
        self.assert_failure(self.prepare(env=env, fault=fault), "RESTRICTED", "output-exists",
                            cleanup="REMOVED")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertEqual(list(self.output.iterdir()), [])

    def test_moved_staging_directory_reports_unknown_cleanup_and_keeps_foreign_entry(self):
        self.compile_app()
        jdk = self.jdk_with_jlink(
            'stage=$PWD\n/bin/mv "$stage" "$stage.moved" || exit $?\n'
            '/bin/mkdir "$stage" || exit $?\n'
            'echo "keep" > "$stage/foreign"\nexit 5\n'
        )
        self.assert_failure(self.prepare(java_home=jdk), "PARTIAL", "link-incomplete", cleanup="UNKNOWN")
        self.assertFalse(self.output.exists())
        moved = list(self.output.parent.glob(".sdk-image-*.moved"))
        replacement = list(self.output.parent.glob(".sdk-image-*/foreign"))
        self.assertEqual(len(moved), 1)
        self.assertEqual((moved[0] / "modules" / SDK_NAME).read_bytes(), self.current)
        self.assertEqual(len(replacement), 1)
        self.assertEqual(replacement[0].read_text(encoding="utf-8"), "keep\n")

    def test_entry_moved_during_rollback_is_preserved_and_cleanup_is_unknown(self):
        app_digest = self.compile_app()
        self.assert_prepared(self.prepare(), app_digest)
        previous = self.output.stat()
        candidate = self.output.with_name("candidate")
        parked_candidate = candidate.with_suffix(".parked")
        fault = self.write_fault("""
import ctypes
import errno
from functools import partial
import os
from pathlib import Path
import sys

real_cdll, real_open = ctypes.CDLL, os.open
candidate = Path(os.environ['TEST_CANDIDATE'])
previous = Path(os.environ['TEST_PREVIOUS'])
parked_candidate = Path(os.environ['TEST_PARKED_CANDIDATE'])

def deny_final_launcher_directory(path, flags, *args, **kwargs):
    if Path(path) == candidate / 'bin':
        raise PermissionError(errno.EACCES, 'injected denial of final launcher directory read')
    return real_open(path, flags, *args, **kwargs)

def wrap_rename(name, *args, **kwargs):
    libc = real_cdll(name, *args, **kwargs)
    if name is None:
        symbol = 'renameatx_np' if sys.platform == 'darwin' else 'renameat2'
        rename = getattr(libc, symbol)
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int

        def rename_after_move(source_fd, source, target_fd, target, flag):
            if source == os.fsencode(candidate.name) and target == b'image':
                candidate.rename(parked_candidate)
                previous.rename(candidate)
            return rename(source_fd, source, target_fd, target, flag)

        setattr(libc, symbol, rename_after_move)
    return libc

ctypes.CDLL, os.open = wrap_rename, partial(deny_final_launcher_directory)
""")
        env = {**self.env, "TEST_CANDIDATE": str(candidate), "TEST_PREVIOUS": str(self.output),
               "TEST_PARKED_CANDIDATE": str(parked_candidate)}
        result = self.prepare(output=candidate, env=env, fault=fault)
        self.assert_failure(result, "RESTRICTED", "output-denied", cleanup="UNKNOWN",
                            publication="UNKNOWN")
        stage, = candidate.parent.glob(".sdk-image-*")
        disputed = stage / "image"
        self.assertFalse(candidate.exists())
        self.assertFalse(parked_candidate.stat().st_mode & 0o111)
        self.assertTrue(os.path.samestat(previous, disputed.stat()))
        self.assert_image_execution(disputed, app_digest)

    def test_replacement_after_cleanup_lookup_is_preserved_and_cleanup_is_unknown(self):
        app_digest = self.compile_app()
        fault = self.write_fault("""
import os
from pathlib import Path

real_lstat = Path.lstat
published = False
swapped = False

def swap_after_lookup(path):
    global published, swapped
    info = real_lstat(path)
    if path == Path(os.environ["TEST_PUBLISHED_OUTPUT"]):
        published = True
    elif published and not swapped and path.name.startswith(".sdk-image-"):
        swapped = True
        path.rename(path.with_suffix(".moved"))
        path.mkdir()
        (path / "foreign").write_text("keep", encoding="utf-8")
    return info

Path.lstat = swap_after_lookup
""")
        env = {**self.env, "TEST_PUBLISHED_OUTPUT": str(self.output)}
        self.assert_failure(self.prepare(env=env, fault=fault), "PARTIAL", "cleanup-unconfirmed",
                            cleanup="UNKNOWN", publication="CONFIRMED")
        moved, = self.output.parent.glob(".sdk-image-*.moved")
        replacement, = self.output.parent.glob(".sdk-image-*/foreign")
        self.assertEqual(replacement.read_text(encoding="utf-8"), "keep")
        self.assertEqual((moved / "modules" / SDK_NAME).read_bytes(), self.current)
        self.assert_image_execution(self.output, app_digest)

    def test_denied_final_lookup_leaves_new_name_absent_and_preserves_previous_image(self):
        app_digest = self.compile_app()
        old = self.output.with_name("old-image")
        self.assertEqual(self.prepare(output=old)[0], 0)
        previous = old.stat()
        fault = self.write_fault("""
import errno
from functools import partial
import os
from pathlib import Path
import stat

real_lstat, real_open = Path.lstat, os.open
output = Path(os.environ['TEST_PUBLISHED_OUTPUT'])
denial = os.environ['TEST_DENIAL']

def assert_sealed(info):
    assert not stat.S_IMODE(info.st_mode) & 0o111, 'image can be searched before confirmation'
    try:
        (output / 'bin/java').stat()
    except PermissionError:
        return
    raise AssertionError('launcher was reachable before confirmation')

def denied_lstat(path):
    if path == output and denial == 'absent-or-present':
        raise PermissionError(errno.EACCES, 'injected denial of final path lookup')
    info = real_lstat(path)
    if path == output and denial == 'present-only':
        assert_sealed(info)
        raise PermissionError(errno.EACCES, 'injected denial of final path lookup')
    return info

def denied_open(path, flags, *args, **kwargs):
    if Path(path) == output and denial == 'read':
        assert_sealed(real_lstat(output))
        raise PermissionError(errno.EACCES, 'injected denial of final directory read')
    return real_open(path, flags, *args, **kwargs)

Path.lstat = denied_lstat
os.open = partial(denied_open)
""")
        for denial, cleanup in (("absent-or-present", "NOT_NEEDED"), ("present-only", "REMOVED"),
                                ("read", "REMOVED")):
            with self.subTest(denial=denial):
                env = {**self.env, "TEST_PUBLISHED_OUTPUT": str(self.output), "TEST_DENIAL": denial}
                self.assert_failure(self.prepare(env=env, fault=fault), "RESTRICTED", "output-denied",
                                    cleanup=cleanup)
                self.assertFalse(self.output.exists())
                self.assertEqual(list(self.output.parent.iterdir()), [old])
                self.assertTrue(os.path.samestat(previous, old.stat()))
                self.assert_image_execution(old, app_digest)

    def prepare_with_denied_readback_and_recovery(self):
        fault = self.write_fault("""
import errno
from functools import partial
import os
from pathlib import Path

real_lstat, real_stat = Path.lstat, os.stat
output = Path(os.environ["TEST_PUBLISHED_OUTPUT"])

def denied_lstat(path):
    info = real_lstat(path)
    if path == output:
        raise PermissionError(errno.EACCES, "injected denial of final path lookup")
    return info

def denied_stat(path, *args, **kwargs):
    if kwargs.get("dir_fd") is not None and path == output.name:
        raise PermissionError(errno.EACCES, "injected denial of recovery lookup")
    return real_stat(path, *args, **kwargs)

Path.lstat, os.stat = denied_lstat, partial(denied_stat)
""")
        env = {**self.env, "TEST_PUBLISHED_OUTPUT": str(self.output)}
        return self.prepare(env=env, fault=fault)

    def test_failed_recovery_keeps_the_unconfirmed_image_inaccessible(self):
        self.compile_app()
        self.assert_failure(self.prepare_with_denied_readback_and_recovery(), "RESTRICTED", "output-denied",
                            cleanup="REMOVED", publication="UNKNOWN")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        try:
            self.assertEqual(self.output.stat().st_mode & 0o111, 0)
            with self.assertRaises(PermissionError):
                (self.output / "bin/java").stat()
        finally:
            self.output.chmod(0o700)  # Let the fixture remove the sealed image.

    if sys.platform == "darwin":
        def grant_inherited_search(self, directory):
            # Darwin's well-known everyone UUID avoids directory-service name lookup.
            acl_text = (b"!#acl 1\n"
                        b"group:ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C:::"
                        b"allow,directory_inherit,only_inherit:execute\n")
            libc = ctypes.CDLL(None, use_errno=True)
            libc.acl_from_text.argtypes = (ctypes.c_char_p,)
            libc.acl_from_text.restype = ctypes.c_void_p
            libc.acl_set_file.argtypes = (ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
            libc.acl_set_file.restype = ctypes.c_int
            libc.acl_free.argtypes = (ctypes.c_void_p,)
            libc.acl_free.restype = ctypes.c_int
            acl = libc.acl_from_text(acl_text)
            self.assertTrue(acl, f"Could not parse fixture ACL: errno {ctypes.get_errno()}")
            try:
                result = libc.acl_set_file(os.fsencode(directory), 0x100, acl)  # ACL_TYPE_EXTENDED
                self.assertEqual(result, 0, f"Could not apply fixture ACL: errno {ctypes.get_errno()}")
            finally:
                libc.acl_free(acl)

        def test_inherited_acl_prevents_publication_when_readback_and_recovery_are_denied(self):
            app_digest = self.compile_app()
            old = self.output.with_name("old-image")
            self.assertEqual(self.prepare(output=old)[0], 0)
            previous = old.stat()
            self.grant_inherited_search(self.output.parent)
            with tempfile.TemporaryDirectory(dir=self.output.parent) as stage:
                probe = Path(stage) / "probe"
                probe.mkdir()
                child = probe / "search-target"
                child.write_bytes(b"synthetic")
                probe.chmod(0o600)
                try:
                    self.assertEqual(probe.stat().st_mode & 0o111, 0)
                    self.assertEqual(child.read_bytes(), b"synthetic")
                finally:
                    probe.chmod(0o700)

            result = self.prepare_with_denied_readback_and_recovery()
            with self.assertRaises(FileNotFoundError):
                self.run_local([self.output / "bin/java", "-m", self.module])
            self.assert_failure(result, "RESTRICTED", "output-acl", cleanup="REMOVED")
            self.assertEqual(list(self.output.parent.iterdir()), [old])
            self.assertTrue(os.path.samestat(previous, old.stat()))
            self.assert_image_execution(old, app_digest)

        def test_final_launcher_acl_present_or_unreadable_prevents_publication(self):
            app_digest = self.compile_app(split=True)
            self.assert_prepared(self.prepare(), app_digest)
            previous = self.output.stat()
            fault = self.write_fault(r"""
import ctypes
import errno
import os
from pathlib import Path

real_cdll = ctypes.CDLL
candidate = Path(os.environ['TEST_CANDIDATE'])
lookup_error = os.environ['TEST_ACL_LOOKUP_ERROR'] == '1'
installed = None

def wrap_libc(name, *args, **kwargs):
    libc = real_cdll(name, *args, **kwargs)
    if name is not None:
        return libc
    rename = libc.renameatx_np
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    get_acl = libc.acl_get_fd_np
    get_acl.argtypes = (ctypes.c_int, ctypes.c_int)
    get_acl.restype = ctypes.c_void_p

    def rename_then_set_acl(source_fd, source, target_fd, target_name, flag):
        global installed
        result = rename(source_fd, source, target_fd, target_name, flag)
        if result == 0 and source == b'linked-java' and target_name == b'java':
            assert not os.access(candidate, os.X_OK)
            fd = os.open('java', os.O_RDONLY, dir_fd=target_fd)
            try:
                installed = os.fstat(fd)
                assert not installed.st_mode & 0o111
                if not lookup_error:
                    # Apply the real ACL without resolving group names in the sandbox.
                    api = real_cdll(None, use_errno=True)
                    api.acl_from_text.argtypes = (ctypes.c_char_p,)
                    api.acl_from_text.restype = ctypes.c_void_p
                    api.acl_set_fd_np.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
                    api.acl_set_fd_np.restype = ctypes.c_int
                    api.acl_free.argtypes = (ctypes.c_void_p,)
                    acl_text = (b"!#acl 1\n"
                                b"group:ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C:::deny:execute\n")
                    acl = api.acl_from_text(acl_text)
                    assert acl
                    try:
                        assert api.acl_set_fd_np(fd, acl, 0x100) == 0
                    finally:
                        api.acl_free(acl)
                assert os.access('java', os.R_OK, dir_fd=target_fd)
            finally:
                os.close(fd)
            Path(os.environ['TEST_INSTALL_MARKER']).touch()
        return result

    def get_acl_or_fail(fd, acl_type):
        if installed is not None:
            info = os.fstat(fd)
            if os.path.samestat(installed, info):
                assert not info.st_mode & 0o111
                if lookup_error:
                    ctypes.set_errno(errno.EIO)
                    return None
        return get_acl(fd, acl_type)

    libc.renameatx_np = rename_then_set_acl
    libc.acl_get_fd_np = get_acl_or_fail
    return libc

ctypes.CDLL = wrap_libc
""")
            for lookup_error, status, reason in (
                (False, "RESTRICTED", "output-acl"),
                (True, "UNSUPPORTED", "output-seal-unavailable"),
            ):
                with self.subTest(lookup_error=lookup_error):
                    candidate = self.output.with_name(f"candidate-acl-{lookup_error}")
                    marker = self.project / f"{candidate.name}.installed"
                    env = {**self.env, "TEST_CANDIDATE": str(candidate),
                           "TEST_INSTALL_MARKER": str(marker),
                           "TEST_ACL_LOOKUP_ERROR": str(int(lookup_error))}
                    result = self.prepare(output=candidate, env=env, fault=fault)
                    self.assertTrue(marker.is_file())
                    self.assertTrue(os.path.samestat(previous, self.output.stat()))
                    self.assert_image_execution(self.output, app_digest)
                    self.assert_failure(result, status, reason, cleanup="REMOVED")
                    with self.assertRaises(FileNotFoundError):
                        self.run_local([candidate / "bin/java", "-m", self.module])
                    self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_unavailable_exclusive_rename_never_publishes(self):
        self.compile_app()
        previous = self.output.with_name("previous")
        previous.mkdir()
        keep = previous / "keep"
        keep.write_text("previous", encoding="utf-8")
        fault = self.write_fault("""
import ctypes
import errno
import os
import sys
from types import SimpleNamespace

real_cdll = ctypes.CDLL
capability = os.environ['TEST_MISSING_CAPABILITY']
if capability == 'platform':
    sys.platform = 'unsupported-platform'

def unsupported(*_args):
    ctypes.set_errno(errno.EOPNOTSUPP)
    return -1

def unavailable(name, *args, **kwargs):
    if name is not None:
        return real_cdll(name, *args, **kwargs)
    if capability == 'platform':
        raise AssertionError('attempted to load a native rename on an unsupported OS')
    if capability == 'api':
        return SimpleNamespace()
    libc = real_cdll(name, *args, **kwargs)
    libc.renameat2 = libc.renameatx_np = unsupported
    return libc

ctypes.CDLL = unavailable
""")
        for capability, cleanup in (("platform", "NOT_NEEDED"), ("api", "NOT_NEEDED"),
                                    ("filesystem", "REMOVED")):
            with self.subTest(capability=capability):
                env = {**self.env, "TEST_MISSING_CAPABILITY": capability}
                self.assert_failure(self.prepare(env=env, fault=fault), "UNSUPPORTED",
                                    "exclusive-publication-unavailable", cleanup=cleanup)
                self.assertEqual(list(self.output.parent.iterdir()), [previous])
                self.assertEqual(keep.read_text(encoding="utf-8"), "previous")

    def test_interrupt_at_activation_confirms_the_reachable_image(self):
        app_digest = self.compile_app()
        old = self.output.with_name("old-image")
        self.assertEqual(self.prepare(output=old)[0], 0)
        previous = old.stat()
        fault = self.write_fault("""
import errno
from functools import partial
import os
from pathlib import Path
import signal

real_fchmod, real_stat = os.fchmod, os.stat
output = Path(os.environ['TEST_PUBLISHED_OUTPUT'])
deny_recovery = os.environ['TEST_DENY_RECOVERY'] == '1'

def interrupt_unseal(fd, mode):
    before = os.fstat(fd)
    real_fchmod(fd, mode)
    if (mode & 0o111 and not before.st_mode & 0o111 and os.path.isdir(fd)
            and os.path.samestat(real_stat(output / 'bin'), before)):
        os.kill(os.getpid(), getattr(signal, os.environ['TEST_INTERRUPT']))

def denied_stat(path, *args, **kwargs):
    if deny_recovery and kwargs.get('dir_fd') is not None and path == output.name:
        raise PermissionError(errno.EACCES, 'injected denial of recovery lookup')
    return real_stat(path, *args, **kwargs)

os.fchmod, os.stat = interrupt_unseal, partial(denied_stat)
""")
        outputs = [old]
        for signame, deny_recovery in (("SIGINT", "0"), ("SIGTERM", "1")):
            with self.subTest(signal=signame, deny_recovery=deny_recovery):
                output = self.output.with_name(f"runtime-{signame.lower()}")
                outputs.append(output)
                env = {**self.env, "TEST_PUBLISHED_OUTPUT": str(output), "TEST_INTERRUPT": signame,
                       "TEST_DENY_RECOVERY": deny_recovery}
                result = self.prepare(env=env, output=output, fault=fault)
                self.assert_image_execution(output, app_digest)
                self.assertTrue(os.path.samestat(previous, old.stat()))
                self.assert_image_execution(old, app_digest)
                self.assert_failure(result, "PARTIAL", "interrupted", cleanup="REMOVED",
                                    publication="CONFIRMED")
        self.assertCountEqual(list(self.output.parent.iterdir()), outputs)

    def test_interrupt_during_descriptor_close_preserves_confirmed_publication_and_cleanup(self):
        app_digest = self.compile_app()
        fault = self.write_fault("""
from functools import partial
import os
import signal

real_open, real_close = os.open, os.close
watched = None

def watch_open(path, flags, *args, **kwargs):
    global watched
    fd = real_open(path, flags, *args, **kwargs)
    if flags & os.O_DIRECTORY:
        kind = os.environ['TEST_CLOSE_KIND']
        name = os.fspath(path)
        if ((kind == 'work' and name.startswith('.sdk-image-'))
                or (kind == 'parent' and name == os.environ['TEST_OUTPUT_PARENT'])):
            watched = fd
    return fd

def interrupt_close(fd):
    global watched
    real_close(fd)
    if fd == watched:
        watched = None
        os.kill(os.getpid(), signal.SIGTERM)

# A callable without method binding also works with Python 3.9's pathlib accessor.
os.open, os.close = partial(watch_open), interrupt_close
""")
        outputs = []
        for kind in ("work", "parent"):
            with self.subTest(descriptor=kind):
                output = self.output.with_name(f"runtime-{kind}")
                env = {**self.env, "TEST_OUTPUT_PARENT": str(self.output.parent), "TEST_CLOSE_KIND": kind}
                self.assert_failure(self.prepare(env=env, output=output, fault=fault),
                                    "PARTIAL", "interrupted", cleanup="REMOVED", publication="CONFIRMED")
                self.assert_image_execution(output, app_digest)
                outputs.append(output)
        self.assertCountEqual(list(self.output.parent.iterdir()), outputs)

    def test_interrupt_just_after_mkdir_leaves_unconfirmed_stage_untouched(self):
        self.compile_app()
        fault = self.write_fault("""
import os
import signal

real_mkdir = os.mkdir
def interrupt_mkdir(path, *args, **kwargs):
    real_mkdir(path, *args, **kwargs)
    if os.fspath(path).startswith('.sdk-image-'):
        os.kill(os.getpid(), signal.SIGTERM)

os.mkdir = interrupt_mkdir
""")
        self.assert_failure(self.prepare(fault=fault), "PARTIAL", "interrupted", cleanup="UNKNOWN")
        self.assertFalse(self.output.exists())
        stages = list(self.output.parent.iterdir())
        self.assertEqual(len(stages), 1)
        self.assertTrue(stages[0].name.startswith(".sdk-image-"))
        self.assertEqual(list(stages[0].iterdir()), [])

    def write_fault(self, fault_source):
        fault = self.project / "fault.py"
        fault.write_text(fault_source, encoding="utf-8")
        return fault


if __name__ == "__main__":
    unittest.main()
