"""Run the documented offline install and Java consumer on genuine local JARs."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "jjamtong/sdk/java"
MODULE = SDK / "otel-context"
CONSUMER = ROOT / "experiments/otel_classpath_install/Consumer.java"
ROLES = ("otel-context", "evidence-contract", "otel-api", "otel-context-api", "otel-common")
EXAMPLE = "sample.otelinstall.Consumer"
RELEASE = "adapter/local-21"
JAVA_OPTIONS = ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVAC_OPTIONS", "CLASSPATH")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def run(command, cwd, *, env=None, **options):
    return subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, timeout=45, **options)


class OtelClasspathInstallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory(prefix="otel-jdk-build-")
        cls.addClassCleanup(temporary.cleanup)
        work = Path(temporary.name).resolve()
        cls.java = Path(os.environ["JDK21_HOME"]).resolve(strict=True)
        cls.java17 = Path(os.environ["JDK17_HOME"]).resolve(strict=True)
        cls.env = {key: value for key, value in os.environ.items() if key not in JAVA_OPTIONS}
        cls.env["PYTHONDONTWRITEBYTECODE"] = "1"
        cls.env["TMPDIR"] = str(work)
        cls.poisoned = dict(cls.env, JAVA_TOOL_OPTIONS="-javaagent:unapproved-agent.jar",
                            JDK_JAVA_OPTIONS="-javaagent:unapproved-agent.jar",
                            _JAVA_OPTIONS="-javaagent:unapproved-agent.jar",
                            JDK_JAVAC_OPTIONS="-processor UnapprovedProcessor", CLASSPATH="unapproved.jar")
        otel = [Path(os.environ[key]).resolve(strict=True) for key in ("OTEL_API", "OTEL_CONTEXT", "OTEL_COMMON")]

        # The existing contract build writes beside its sources. Run an unchanged copy
        # in the temporary fixture so that the original checkout can be read-only.
        contract = work / "contract"
        shutil.copytree(SDK / "evidence-contract", contract, ignore=shutil.ignore_patterns("build", "__pycache__"))
        for directory, _, _ in os.walk(contract):
            Path(directory).chmod(0o700)
        subprocess.run([sys.executable, "-B", contract / "build.py", "--java-home", cls.java],
                       cwd=work, env=cls.env, capture_output=True, check=True, timeout=45)
        evidence_jar = contract / "build/evidence-contract.jar"
        adapter = work / "adapter output"
        result = run([
            sys.executable, "-B", MODULE / "build.py",
            "--java-home", cls.java, "--java21-home", cls.java, "--output-dir", adapter,
            "--release-id", RELEASE, "--evidence-contract", evidence_jar,
            "--otel-api", otel[0], "--otel-context", otel[1], "--otel-common", otel[2],
        ], work, env=cls.poisoned)
        if result.returncode or result.stderr:
            raise AssertionError((result.stdout, result.stderr))
        cls.jars = dict(zip(ROLES, (adapter / "otel-context.jar", evidence_jar, *otel)))
        cls.build_report = json.loads((adapter / "verification.json").read_text(encoding="utf-8"))
        cls.contract_report = json.loads((evidence_jar.parent / "verification.json").read_text(encoding="utf-8"))

    def setUp(self):
        temp = TemporaryDirectory(prefix="otel-classpath-")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.inbox = self.work / "inbox"
        self.project = self.work / "project with spaces"
        self.project.mkdir()
        self.selection = {}
        self.approval = {}
        for index, (role, jar) in enumerate(self.jars.items()):
            # All selected files share a basename, and no input file name identifies a role.
            destination = self.inbox / f"received {index}" / "distribution.jar"
            destination.parent.mkdir(parents=True)
            shutil.copyfile(jar, destination)
            release = (RELEASE, "contract/v2", "1.66.0", "1.66.0", "1.66.0")[index]
            self.selection[role] = {"releaseId": release, "path": str(destination.relative_to(self.inbox))}
            self.approval[role] = {"releaseId": release, "sha256": digest(jar)}
        self.configs()

    def configs(self):
        for name, fields in (("selected.json", self.selection), ("approved.json", self.approval)):
            (self.inbox / name).write_text(json.dumps(fields), encoding="utf-8")

    def cli(self, destination="installed"):
        parent, _, name = destination.rpartition("/")
        return [
            sys.executable, "-B", MODULE / "install_classpath.py",
            "--java-home", self.java, "--input-root", self.inbox, "--selection", "selected.json",
            "--approval", "approved.json", "--project-root", self.project,
            "--destination-parent", parent or ".", "--install-name", name,
        ]

    def example_cli(self, destination):
        return [sys.executable, "-B", MODULE / "install_classpath.py", "run-example",
                "--java-home", self.java, "--input-root", self.inbox, "--approval", "approved.json",
                "--install-dir", destination]

    def startup(self, source, **variables):
        startup = self.work / "startup"
        startup.mkdir(exist_ok=True)
        (startup / "sitecustomize.py").write_text(dedent(source), encoding="utf-8")
        return dict(self.poisoned, PYTHONPATH=str(startup), **variables)

    def response(self, result, status):
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.returncode, 0 if status == "INSTALLED" else 1, result.stdout)
        self.assertNotIn(str(self.work), result.stdout)
        value = json.loads(result.stdout)
        self.assertEqual(value["status"], status, value)
        if status != "INSTALLED":
            self.assertNotIn("classpath", value)
            self.assertNotIn("artifacts", value)
            self.assertNotIn("sha256", value)
        return value

    def denied(self, status, reason, *flags, destination="installed", staged=False, **options):
        result = run([*self.cli(destination), *flags], self.work, env=self.poisoned, **options)
        value = self.response(result, status)
        self.assertEqual(value["reason"], reason)
        self.assertFalse((self.project / destination).is_dir())
        self.assertEqual(len(list(self.project.rglob(".otel-install-*"))), int(staged))
        return value

    def java_command(self, name, *args):
        # Same environment cleanup and explicit classpaths as the README.
        return run([self.java / "bin" / name, *args], self.project, env=self.env)

    def consume(self, destination, source_dir, *, nested=False):
        result = self.response(run(self.cli(destination), self.work, env=self.poisoned), "INSTALLED")
        paths = tuple(f"{destination}/{role}.jar" for role in ROLES)
        cp = result["classpath"]
        explicit = os.pathsep.join(paths)
        self.assertEqual(cp, "./" + explicit if explicit.startswith("@") else explicit)
        self.assertEqual((self.project / destination / "classpath.txt").read_text(encoding="utf-8"), cp + "\n")
        self.assertEqual(result["artifacts"], {
            role: {"path": path, "sha256": self.approval[role]["sha256"].lower()}
            for role, path in zip(ROLES, paths)
        })
        for path, role in zip(paths, ROLES):
            self.assertEqual(digest(self.project / path), digest(self.jars[role]))

        source_dir = self.project / source_dir
        source_dir.mkdir(parents=True)
        source = source_dir / "Consumer.java"
        shutil.copyfile(CONSUMER, source)
        sources = [source]
        main = EXAMPLE
        if nested:
            launcher = self.project / "launch/Start.java"
            launcher.parent.mkdir()
            launcher.write_text(
                "package dispatch; public class Start { public static void main(String[] args) { "
                "sample.otelinstall.Consumer.main(args); } }\n", encoding="utf-8",
            )
            sources.append(launcher)
            main = "dispatch.Start"
        output = source_dir / "fresh-classes"
        output.mkdir()
        shutil.copyfile(self.jars["otel-api"], self.project / destination / "unlisted.jar")
        compiled = self.java_command("javac", "--release", "21", "-proc:none", "-Xlint:all", "-Werror",
                                     "-cp", cp, "-d", output, *sources)
        self.assertEqual((compiled.returncode, compiled.stdout, compiled.stderr), (0, "", ""))
        args = [RELEASE, *(arg for role, path in zip(ROLES, paths)
                           for arg in (path, self.approval[role]["sha256"]))]
        launch = ["-XX:-UsePerfData", "-cp", os.pathsep.join((str(output), cp)), main, *args]
        completed = self.java_command("java", *launch)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(completed.stderr, "")
        self.assertEqual(dict(line.split("=", 1) for line in completed.stdout.splitlines()), {
            "contextStatus": "CONTEXT_AVAILABLE", "adapterRelease": RELEASE,
            **{f"{role}.path": path for role, path in zip(ROLES, paths)},
            **{f"{role}.sha256": self.approval[role]["sha256"].lower() for role in ROLES},
        })
        return launch

    def test_root_app_with_explicit_selection(self):
        self.assertEqual(self.build_report["release_id"], RELEASE)
        self.assertEqual(self.build_report["artifact_sha256"], digest(self.jars["otel-context"]))
        self.assertEqual(self.contract_report["artifact_sha256"], digest(self.jars["evidence-contract"]))
        self.assertIn("21.", self.build_report["java"])
        self.assertIn("21.", self.contract_report["java"])
        self.assertTrue(self.build_report["api_tests"])
        self.assertTrue(self.build_report["virtual_thread_tests"])
        # Unselected JARs include identical basenames and even a different valid JAR.
        shutil.copyfile(self.jars["otel-api"], self.inbox / "distribution.jar")
        shutil.copyfile(self.jars["otel-common"], self.inbox / "received 0/unlisted.jar")
        self.consume("deps", "src")

    def test_install_through_search_only_directories(self):
        selected_parent = (self.inbox / self.selection["otel-api"]["path"]).parent
        for directory, mode in ((self.work, 0o100), (self.inbox, 0o100),
                                (selected_parent, 0o100)):
            self.addCleanup(directory.chmod, directory.stat().st_mode & 0o777)
            directory.chmod(mode)
        self.project.chmod(0o300)
        try:
            installed = self.response(run(self.cli("explicit"), self.work, env=self.poisoned), "INSTALLED")
        finally:
            self.project.chmod(0o700)
        for artifact in installed["artifacts"].values():
            self.assertEqual(digest(self.project / artifact["path"]), artifact["sha256"])
        self.consume("local dependencies", "src")

    def test_nested_consumer_and_uppercase_pins(self):
        for item in self.approval.values():
            item["sha256"] = item["sha256"].upper()
        self.configs()
        launch = self.consume("build output sdk", "components/shipping/lib/src", nested=True)
        launch[-1] = "0" * 64
        refused = self.java_command("java", *launch)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "status=UNKNOWN reason=sha256-mismatch\n", ""))

    def test_at_prefix_classpath_compiles_and_runs(self):
        self.consume("@local sdk", "component/src")

    def readme_command(self, section):
        readme = (MODULE / "README.md").read_text(encoding="utf-8")
        command = readme.split(section, 1)[1].split("```sh\n", 1)[1].split("```", 1)[0]
        env = dict(self.poisoned, JJAMTONG=str(ROOT), INBOX=str(self.inbox),
                   PROJECT=str(self.project), JDK21_HOME=str(self.java))
        return run(["/bin/sh", "-c", command], self.work, env=env)

    def test_readme_launcher_reports_approved_provenance(self):
        for item in self.approval.values():
            item["sha256"] = item["sha256"].upper()
        self.configs()
        installed = self.response(self.readme_command("## 오프라인 클래스 경로 설치"), "INSTALLED")
        launched = self.readme_command("### 앱에서 확인")
        self.assertEqual((launched.returncode, launched.stderr), (0, ""))
        expected = ["contextStatus=CONTEXT_AVAILABLE", f"adapterRelease={RELEASE}"]
        for role, artifact in installed["artifacts"].items():
            expected.extend((f"{role}.path={artifact['path']}", f"{role}.sha256={artifact['sha256']}"))
        self.assertEqual(launched.stdout.splitlines(), expected)
        self.approval["otel-common"]["sha256"] = "0" * 64
        self.configs()
        refused = self.readme_command("### 앱에서 확인")
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "status=UNKNOWN reason=sha256-mismatch\n", ""))

    def test_example_emits_exact_utf8_provenance_under_output_encodings(self):
        env = self.poisoned.copy()
        env.pop("PYTHONIOENCODING", None)
        env.pop("PYTHONUTF8", None)
        for destination, launch_env in (
            ("승인된 SDK", dict(env, LC_ALL="C")),
            ("관측 SDK", dict(env, LC_ALL="C.UTF-8", PYTHONIOENCODING="ascii")),
        ):
            with self.subTest(destination=destination):
                self.response(run(self.cli(destination), self.work, env=launch_env), "INSTALLED")
                result = subprocess.run(self.example_cli(destination), cwd=self.project, env=launch_env,
                                        capture_output=True, timeout=45)
                expected = ["contextStatus=CONTEXT_AVAILABLE", f"adapterRelease={RELEASE}"]
                for role in ROLES:
                    expected.extend((f"{role}.path={destination}/{role}.jar",
                                     f"{role}.sha256={self.approval[role]['sha256']}"))
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, ("\n".join(expected) + "\n").encode("utf-8"), b""))

    def test_nested_example_compiles_and_runs_from_verified_private_copies(self):
        self.project = self.project / "modules/fulfillment"
        self.project.mkdir(parents=True)
        destination = "private sdk"
        installed = self.response(run(self.cli(destination), self.work, env=self.poisoned), "INSTALLED")
        env = self.startup("""
            import os, sys
            from pathlib import Path

            def change_installed(event, args):
                if event != 'subprocess.Popen':
                    return
                executable, command, cwd, _ = args
                if Path(executable).name == 'javac' and '-d' in command:
                    path = os.environ['TEST_ADAPTER']
                elif 'sample.otelinstall.Consumer' in command:
                    path = os.environ['TEST_COMMON']
                else:
                    return
                if cwd is None or Path(cwd).stat().st_mode & 0o077:
                    raise RuntimeError('Java tool must run in a private working directory')
                Path(path).write_bytes(b'changed at Java tool handoff')

            sys.addaudithook(change_installed)
        """, TEST_ADAPTER=str(self.project / installed["artifacts"]["otel-context"]["path"]),
            TEST_COMMON=str(self.project / installed["artifacts"]["otel-common"]["path"]))
        result = run(self.example_cli(destination), self.project, env=env)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        self.assertEqual(dict(line.split("=", 1) for line in result.stdout.splitlines()), {
            "contextStatus": "CONTEXT_AVAILABLE", "adapterRelease": RELEASE,
            **{f"{role}.path": info["path"] for role, info in installed["artifacts"].items()},
            **{f"{role}.sha256": info["sha256"] for role, info in installed["artifacts"].items()},
        })
        for key in ("TEST_ADAPTER", "TEST_COMMON"):
            self.assertEqual(Path(env[key]).read_bytes(), b"changed at Java tool handoff")
        refused = run(self.example_cli(destination), self.project, env=self.poisoned)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "status=UNKNOWN reason=sha256-mismatch\n", ""))

    def test_readme_launcher_checks_approval_before_compiling(self):
        # Leave classpath.txt absent so any attempt to use it or compile before
        # checking approval produces a different terminal result.
        approved = self.inbox / "approved.json"
        for mode, status, reason in ((0, "RESTRICTED", "input-denied"),
                                     (None, "UNKNOWN", "approval-missing")):
            with self.subTest(mode=mode):
                if mode is None:
                    approved.unlink()
                else:
                    approved.chmod(mode)
                completed = self.readme_command("### 앱에서 확인")
                self.assertEqual((completed.returncode, completed.stdout, completed.stderr),
                                 (1, f"status={status} reason={reason}\n", ""))
                self.assertEqual(list(self.project.iterdir()), [])

    def test_tamper_rejected_without_replacing_existing_install(self):
        launch = self.consume("stable", "app")
        before = {path.name: path.read_bytes() for path in (self.project / "stable").iterdir()}
        selected = self.inbox / self.selection["otel-context"]["path"]
        with ZipFile(selected, "a") as jar:
            jar.writestr("changed.txt", "unapproved")
        self.denied("MISMATCH", "sha256-mismatch")
        result = self.response(run(self.cli("stable"), self.work, env=self.env), "MISMATCH")
        self.assertEqual(result["role"], "otel-context")
        self.assertEqual({path.name: path.read_bytes() for path in (self.project / "stable").iterdir()}, before)
        installed = self.project / "stable/otel-context.jar"
        with ZipFile(installed, "a") as jar:
            jar.writestr("changed.txt", "unapproved after installation")
        refused = self.java_command("java", *launch)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "status=UNKNOWN reason=sha256-mismatch\n", ""))

    def test_missing_approval_and_missing_selected_input(self):
        self.denied("UNKNOWN", "approval-missing", "--approval", "absent.json")
        approval = self.approval.pop("otel-context-api")
        self.configs()
        self.assertEqual(self.denied("UNKNOWN", "approval-missing")["role"], "otel-context-api")
        self.approval["otel-context-api"] = approval
        self.configs()
        (self.inbox / self.selection["otel-context-api"]["path"]).unlink()
        self.denied("UNKNOWN", "input-missing")

    def test_release_mismatch_and_unsupported_jdk(self):
        self.denied("UNSUPPORTED", "jdk-version", "--java-home", self.java17)
        self.selection["evidence-contract"]["releaseId"] = "different-release"
        self.configs()
        self.assertEqual(self.denied("MISMATCH", "release-id-mismatch")["role"], "evidence-contract")

    def test_approved_release_must_agree_with_adapter_manifest(self):
        installed = self.response(run(self.cli("stable"), self.work, env=self.poisoned), "INSTALLED")
        self.approval["otel-context"]["releaseId"] = "another/approved"
        self.selection["otel-context"]["releaseId"] = "another/approved"
        self.configs()
        failed = self.denied("MISMATCH", "adapter-release-mismatch", staged=True)
        self.assertEqual(failed["role"], "otel-context")
        refused = run(self.example_cli("stable"), self.project, env=self.poisoned)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "status=MISMATCH reason=adapter-release-mismatch\n", ""))
        for artifact in installed["artifacts"].values():
            self.assertEqual(digest(self.project / artifact["path"]), artifact["sha256"])

    def test_record_separators_are_rejected_on_both_cli_paths(self):
        for separator in ("\n", "\u0085", "\u2028", "\u2029"):
            with self.subTest(separator=repr(separator)):
                destination = f"local{separator}sdk"
                self.denied("RESTRICTED", "path-out-of-scope", destination=destination)
                refused = run(self.example_cli(destination), self.project, env=self.poisoned)
                self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                                 (1, "status=RESTRICTED reason=path-out-of-scope\n", ""))
                self.assertEqual(list(self.project.iterdir()), [])

    def test_direct_consumer_rejects_a_record_separator_in_jar_path(self):
        launch = self.consume("stable", "src")
        destination = "new\u2028line"
        (self.project / "stable").rename(self.project / destination)
        changed = [arg.replace("stable/", f"{destination}/") for arg in launch]
        refused = self.java_command("java", *changed)
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "status=UNKNOWN reason=unexpected-code-source\n", ""))

    def test_approved_corrupt_archive_and_wrong_role(self):
        path = self.inbox / self.selection["otel-api"]["path"]
        path.write_bytes(b"PK\x03\x04")
        self.approval["otel-api"]["sha256"] = digest(path)
        self.configs()
        self.assertEqual(self.denied("UNSUPPORTED", "jar-format")["role"], "otel-api")
        shutil.copyfile(self.jars["otel-common"], path)
        self.approval["otel-api"]["sha256"] = digest(path)
        self.configs()
        self.denied("UNSUPPORTED", "java-classpath", staged=True)

    def test_approved_jars_over_either_size_limit_are_unsupported(self):
        role = "otel-api"
        selected = self.inbox / self.selection[role]["path"]
        for byte_limit, compression, reason in (
            (16, ZIP_STORED, "input-byte-limit"), (64, ZIP_DEFLATED, "expanded-byte-limit"),
        ):
            with self.subTest(reason=reason):
                shutil.copyfile(self.jars[role], selected)
                with ZipFile(selected, "a", compression=compression) as jar, jar.open("large.bin", "w") as stream:
                    for _ in range(byte_limit):
                        stream.write(bytes(1024 * 1024))
                self.assertEqual(selected.stat().st_size > 16 * 1024 * 1024, compression == ZIP_STORED)
                self.approval[role]["sha256"] = digest(selected)
                self.configs()
                self.assertEqual(self.denied("UNSUPPORTED", reason)["role"], role)

    def test_jar_changed_during_read_reports_partial(self):
        selected = self.inbox / self.selection["otel-api"]["path"]
        env = self.startup("""
            import os
            from pathlib import Path

            path = Path(os.environ['TEST_SELECTED'])
            selected = path.stat()
            original = os.fstat
            seen = 0

            def fstat(fd):
                global seen
                info = original(fd)
                if os.path.samestat(selected, info):
                    seen += 1
                    if seen == 2:
                        path.write_bytes(b'changed while open')
                        return original(fd)
                return info

            os.fstat = fstat
        """, TEST_SELECTED=str(selected))
        result = run(self.cli(), self.work, env=env)
        self.assertEqual(self.response(result, "PARTIAL")["reason"], "read-incomplete")
        self.assertEqual(selected.read_bytes(), b"changed while open")
        self.assertEqual(list(self.project.iterdir()), [])

    def test_class_path_manifest_cannot_add_approved_or_unlisted_jars(self):
        selected = self.inbox / self.selection["otel-context"]["path"]
        with ZipFile(self.jars["otel-context"]) as original, ZipFile(selected, "w") as replacement:
            for entry in original.infolist():
                data = original.read(entry)
                if entry.filename == "META-INF/MANIFEST.MF":
                    data = data.rstrip() + b"\r\ncLaSs-PaTh: ../unlisted.jar\r\n\r\n"
                replacement.writestr(entry, data)
        self.approval["otel-context"]["sha256"] = digest(selected)
        self.configs()
        self.assertEqual(self.denied("UNSUPPORTED", "jar-manifest")["role"], "otel-context")

    def test_no_install_on_denied_input_or_output(self):
        path = self.inbox / self.selection["otel-api"]["path"]
        path.chmod(0)
        self.denied("RESTRICTED", "input-denied")
        path.chmod(0o600)
        vendor = self.project / "vendor"
        vendor.mkdir(mode=0o500)
        self.denied("RESTRICTED", "output-denied", destination="vendor/publish")
        self.assertEqual(list(vendor.iterdir()), [])

    def test_traversal_permission_error_is_restricted(self):
        selected = self.inbox / self.selection["otel-api"]["path"]
        env = self.startup("""
            import errno, os
            from pathlib import Path

            blocked = Path(os.environ['TEST_SELECTED'])
            parent = blocked.parent.stat()
            native = os.stat

            def info(path, *args, dir_fd=None, **kwargs):
                if path == blocked.name and dir_fd is not None:
                    if os.path.samestat(os.fstat(dir_fd), parent):
                        raise PermissionError(errno.EACCES, 'input traversal denied')
                return native(path, *args, dir_fd=dir_fd, **kwargs)

            os.stat = info
        """, TEST_SELECTED=str(selected))
        result = run(self.cli(), self.work, env=env)
        self.assertEqual(self.response(result, "RESTRICTED")["reason"], "input-denied")
        self.assertEqual(list(self.project.iterdir()), [])

    def test_scope_rejects_link_and_traversal(self):
        good = deepcopy(self.selection)
        path = self.inbox / "linked.jar"
        path.symlink_to(self.jars["otel-api"])
        self.selection["otel-api"]["path"] = "linked.jar"
        self.configs()
        self.denied("RESTRICTED", "path-out-of-scope")
        approved_path = self.inbox / good["otel-api"]["path"]
        (self.inbox / "linked directory").symlink_to(approved_path.parent, target_is_directory=True)
        self.selection["otel-api"]["path"] = f"linked directory/{approved_path.name}"
        self.configs()
        self.denied("RESTRICTED", "path-out-of-scope")
        self.selection = good
        self.configs()
        outside = self.work / "outside"
        outside.mkdir()
        (self.project / "linked").symlink_to(outside, target_is_directory=True)
        self.denied("RESTRICTED", "path-out-of-scope", destination="linked/new")
        self.denied("RESTRICTED", "path-out-of-scope", destination="../outside/new")
        self.denied("RESTRICTED", "path-out-of-scope", "--install-name", "nested/new")
        self.denied("RESTRICTED", "path-out-of-scope", "--project-root", "//")
        self.assertEqual(list(outside.iterdir()), [])

    def test_destination_parent_and_new_child_are_both_required(self):
        for flag in ("--destination-parent", "--install-name"):
            with self.subTest(flag=flag):
                command = self.cli()
                index = command.index(flag)
                del command[index:index + 2]
                result = run(command, self.work, env=self.poisoned)
                self.assertEqual(self.response(result, "RESTRICTED")["reason"], "output-grant-missing")
                self.assertEqual(list(self.project.iterdir()), [])

    def test_write_interruption_is_partial_and_leaves_only_private_stage(self):
        def file_limit():
            resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))

        self.denied("PARTIAL", "output-incomplete", staged=True, preexec_fn=file_limit)
        staged, = self.project.iterdir()
        self.assertEqual(staged.stat().st_mode & 0o077, 0)

    def test_stage_open_denied_leaves_no_public_installation(self):
        self.denied("RESTRICTED", "output-denied", staged=True, preexec_fn=lambda: os.umask(0o777))
        staged, = self.project.iterdir()
        self.assertEqual(staged.stat().st_mode & 0o777, 0)

    def test_existing_empty_directory_is_preserved(self):
        install = self.project / "installed"
        install.mkdir()
        inode = install.stat().st_ino
        result = self.response(run(self.cli(), self.work, env=self.env), "RESTRICTED")
        self.assertEqual(result["reason"], "output-exists")
        self.assertEqual(install.stat().st_ino, inode)
        self.assertEqual(list(install.iterdir()), [])

    def test_concurrent_install_has_one_winner(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(run, self.cli(), self.work, env=self.env) for _ in range(2)]
            completed = sorted((future.result() for future in results), key=lambda result: result.returncode)
        self.response(completed[0], "INSTALLED")
        self.assertEqual(self.response(completed[1], "RESTRICTED")["reason"], "output-exists")
        self.assertLessEqual(len(list(self.project.glob(".otel-install-*"))), 1)
        self.assertEqual(digest(self.project / "installed/otel-context.jar"), digest(self.jars["otel-context"]))

    def test_sigterm_before_publication_is_partial(self):
        startup = self.work / "startup"
        startup.mkdir()
        # Deliver the signal at the Java probe handoff.
        (startup / "sitecustomize.py").write_text(
            "import os, signal, sys\n"
            "def interrupt(event, args):\n"
            "    if event == 'subprocess.Popen' and '--check' in args[1]:\n"
            "        if not os.path.isfile('classpath.txt'):\n"
            "            raise RuntimeError('Installer did not reach private staging')\n"
            "        with open('peer.txt', 'wb') as peer:\n"
            "            peer.write(b'preserve')\n"
            "        signal.raise_signal(signal.SIGTERM)\n"
            "sys.addaudithook(interrupt)\n",
            encoding="utf-8",
        )
        result = run(self.cli(), self.work, env=dict(self.env, PYTHONPATH=str(startup)))
        self.assertEqual(self.response(result, "PARTIAL")["reason"], "interrupted")
        staged, = self.project.iterdir()
        self.assertTrue(staged.name.startswith(".otel-install-"))
        self.assertEqual((staged / "peer.txt").read_bytes(), b"preserve")

    def test_project_move_detected_before_commit_leaves_both_paths_unpublished(self):
        moved = self.work / "moved"
        env = self.startup("""
            import os, signal
            from pathlib import Path

            native = signal.pthread_sigmask
            def enter_commit(how, signals):
                if how == signal.SIG_BLOCK and signal.SIGTERM in signals:
                    project = Path(os.environ['TEST_PROJECT'])
                    moved = Path(os.environ['TEST_MOVED'])
                    assert len(list(project.glob('.otel-install-*/classpath.txt'))) == 1
                    project.rename(moved)
                    project.mkdir()
                    (project / 'peer.txt').write_bytes(b'untouched')
                return native(how, signals)

            signal.pthread_sigmask = enter_commit
        """, TEST_PROJECT=str(self.project), TEST_MOVED=str(moved))
        result = run(self.cli(), self.work, env=env)
        self.assertEqual(self.response(result, "RESTRICTED")["reason"], "output-directory-changed")
        self.assertEqual(list(self.project.iterdir()), [self.project / "peer.txt"])
        self.assertEqual((self.project / "peer.txt").read_bytes(), b"untouched")
        staged, = moved.iterdir()
        self.assertTrue(staged.name.startswith(".otel-install-"))
        self.assertFalse((moved / "installed").exists())

    def test_stage_replaced_after_validation_is_not_published(self):
        moved = self.work / "validated-stage"
        env = self.startup("""
            import os, signal
            from pathlib import Path

            native = signal.pthread_sigmask
            def enter_commit(how, signals):
                if how == signal.SIG_BLOCK and signal.SIGTERM in signals:
                    project = Path(os.environ['TEST_PROJECT'])
                    stage, = project.glob('.otel-install-*')
                    assert (stage / 'classpath.txt').is_file()
                    stage.rename(os.environ['TEST_MOVED'])
                    stage.mkdir(mode=0o700)
                    (stage / 'otel-context.jar').write_bytes(b'unchecked')
                return native(how, signals)

            signal.pthread_sigmask = enter_commit
        """, TEST_PROJECT=str(self.project), TEST_MOVED=str(moved))
        result = run(self.cli(), self.work, env=env)
        self.assertEqual(self.response(result, "RESTRICTED")["reason"], "output-directory-changed")
        stage, = self.project.iterdir()
        self.assertTrue(stage.name.startswith(".otel-install-"))
        self.assertEqual((stage / "otel-context.jar").read_bytes(), b"unchecked")
        self.assertEqual(digest(moved / "otel-context.jar"), self.approval["otel-context"]["sha256"])

    def test_parent_is_granted_before_jdk_probe(self):
        parent = self.project
        moved = self.work / "moved"
        env = self.startup("""
            import os, sys
            from pathlib import Path

            def move_parent(event, args):
                if event == 'subprocess.Popen' and '-version' in args[1]:
                    parent = Path(os.environ['TEST_PARENT'])
                    if not Path(os.environ['TEST_MOVED']).exists():
                        parent.rename(os.environ['TEST_MOVED'])
                        parent.mkdir()
                        (parent / 'peer.txt').write_bytes(b'preserve')

            sys.addaudithook(move_parent)
        """, TEST_PARENT=str(parent), TEST_MOVED=str(moved))
        result = run(self.cli(), self.work, env=env)
        self.assertEqual(self.response(result, "RESTRICTED")["reason"], "output-directory-changed")
        self.assertEqual(list(moved.iterdir()), [])
        self.assertEqual(list(parent.iterdir()), [parent / "peer.txt"])
        self.assertEqual((parent / "peer.txt").read_bytes(), b"preserve")

    def native_boundary(self, action, parent):
        moved = self.work / f"moved-{action}"
        observed = self.work / "native-observation"
        env = self.startup("""
            import ctypes, errno, os, sys
            from pathlib import Path

            action = os.environ['TEST_ACTION']
            parent = Path(os.environ['TEST_PARENT'])
            moved = Path(os.environ['TEST_MOVED'])
            final = parent / 'explicit'
            symbol, expected_flag = ('renameatx_np', 4) if sys.platform == 'darwin' else ('renameat2', 1)
            original = ctypes.CDLL.__getattr__

            def move_parent():
                parent.rename(moved)
                parent.mkdir()
                (parent / 'peer.txt').write_bytes(b'untouched')

            def lookup(library, name):
                native = original(library, name)
                if name != symbol:
                    return native

                def rename(source_fd, source, target_fd, target, flags):
                    native.argtypes, native.restype = rename.argtypes, rename.restype
                    assert flags == expected_flag and target == b'explicit'
                    assert os.path.samestat(os.fstat(target_fd), parent.stat())
                    assert (parent / os.fsdecode(source) / 'classpath.txt').is_file()
                    if action == 'move-after-check':
                        move_parent()
                    if action == 'collision':
                        final.mkdir()
                        Path(os.environ['TEST_OBSERVED']).write_text(str(final.stat().st_ino), encoding='ascii')
                    if action == 'unsupported':
                        ctypes.set_errno(errno.EOPNOTSUPP)
                        return -1
                    result = native(source_fd, source, target_fd, target, flags)
                    if action == 'move-after-rename':
                        assert result == 0 and (final / 'classpath.txt').is_file()
                        move_parent()
                    return result

                return rename

            ctypes.CDLL.__getattr__ = lookup
        """, TEST_ACTION=action, TEST_PARENT=str(parent), TEST_MOVED=str(moved), TEST_OBSERVED=str(observed))
        destination = (parent.relative_to(self.project) / "explicit").as_posix()
        result = run(self.cli(destination), self.work, env=env)
        return result, moved, observed

    def test_atomic_rename_preserves_an_empty_destination_created_at_commit(self):
        parent = self.project
        result, _, observed = self.native_boundary("collision", parent)
        self.assertEqual(self.response(result, "RESTRICTED")["reason"], "output-exists")
        final = parent / "explicit"
        self.assertEqual(final.stat().st_ino, int(observed.read_text(encoding="ascii")))
        self.assertEqual(list(final.iterdir()), [])

    def test_unsupported_exclusive_rename_never_uses_a_replacing_rename(self):
        parent = self.project
        result, _, _ = self.native_boundary("unsupported", parent)
        self.assertEqual(self.response(result, "UNSUPPORTED")["reason"], "output-filesystem")
        self.assertFalse((parent / "explicit").exists())

    def test_pre_rename_move_cannot_publish_in_a_nested_parent(self):
        parent = self.project / "feature" / "dispatch"
        parent.mkdir(parents=True)
        result, moved, _ = self.native_boundary("move-after-check", parent)
        self.assertFalse((parent / "explicit").exists())
        self.assertFalse((moved / "explicit").exists())
        self.assertEqual(self.response(result, "UNSUPPORTED")["reason"], "output-scope-unprotected")
        self.assertFalse(moved.exists(), "The installer called rename for an unprotected target")
        self.assertEqual(list(parent.iterdir()), [])

    def test_project_move_after_rename_leaves_replacement_untouched(self):
        original = self.project.stat()
        result, moved, _ = self.native_boundary("move-after-rename", self.project)
        self.assertEqual(self.response(result, "PARTIAL")["reason"], "output-unconfirmed")
        self.assertTrue(os.path.samestat(original, moved.stat()))
        self.assertEqual(list(self.project.iterdir()), [self.project / "peer.txt"])
        self.assertEqual((self.project / "peer.txt").read_bytes(), b"untouched")
        for role in ROLES:
            self.assertEqual(digest(moved / "explicit" / f"{role}.jar"), self.approval[role]["sha256"])


if __name__ == "__main__":
    unittest.main()
