"""Run #340 with real JVMs and staged JARs from a read-only checkout.

Set JDK17_HOME and JDK21_HOME to local JDK homes, and OTEL_API, OTEL_CONTEXT,
and OTEL_COMMON to OpenTelemetry 1.66.0 JARs. From the repository root run:
    JJAMTONG_REQUIRE_LOCAL_OPERATION=1 python3 -B -m unittest -v tests.test_sdk_local_operation
Use a writable TMPDIR. The test compiles and runs standalone single-JAR and
split-JAR consumers with no build cache or network. It prints their local API
results for matched, mismatched and denied evidence and for failures in lazy
OpenTelemetry context initialization. The required flag makes missing inputs a
failure.
"""

from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "jjamtong/sdk/java"
FIXTURE = ROOT / "experiments/sdk_local_operation/LocalJob.java"
PINS = ("JDK17_HOME", "JDK21_HOME", "OTEL_API", "OTEL_CONTEXT", "OTEL_COMMON")

SINGLE = """package marsh.cli;

import demo.operation.LocalJob;
import java.io.IOException;

public final class Export {
    public static void main(String[] args) throws Exception {
        if (!artifact().equals(args[6])) throw new AssertionError("wrong export artifact");
        LocalJob.run("weekly-export", Export.class, Export::export,
                "sample-private-argument.exported", args);
    }
    private static String artifact() { return "@ARTIFACT@"; }

    private static String export(String input, IOException failure) throws IOException {
        if (failure != null) throw failure;
        return input + ".exported";
    }
}
"""

WORKER = """package stock.shelf;

import java.io.IOException;

public final class Rebalance {
    public static String artifact() { return "@ARTIFACT@"; }

    public String move(String input, IOException failure) throws IOException {
        if (failure != null) throw failure;
        return "sample-result-" + input.length();
    }
}
"""

SPLIT = """package dock.terminal;

import demo.operation.LocalJob;
import stock.shelf.Rebalance;

public final class Command {
    public static void main(String[] args) throws Exception {
        if (!Rebalance.artifact().equals(args[6])) throw new AssertionError("wrong worker artifact");
        LocalJob.run("reorder-stock", Rebalance.class, new Rebalance()::move, "sample-result-23", args);
    }
}
"""


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


class LocalOperationTest(unittest.TestCase):
    def run_local(self, cwd, *command):
        result = subprocess.run(command, cwd=cwd, env=self.test_env, text=True,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    @staticmethod
    def tool(home, name):
        return home / "bin" / (name + ".exe" if os.name == "nt" else name)

    def build_products(self, work, java17, java21, otel):
        # The contract build script writes beside its sources. Stage it before running.
        contract_dir = work / "contract"
        shutil.copytree(SDK / "evidence-contract/src", contract_dir / "src")
        shutil.copyfile(SDK / "evidence-contract/build.py", contract_dir / "build.py")
        contract = contract_dir / "build/evidence-contract.jar"
        self.run_local(work, sys.executable, "-B", contract_dir / "build.py", "--java-home", java17)
        adapter_dir = work / "adapter"
        build_result = self.run_local(
            work, sys.executable, "-B", SDK / "otel-context/build.py",
            "--java-home", java17, "--java21-home", java21, "--evidence-contract", contract,
            "--otel-api", otel[0], "--otel-context", otel[1], "--otel-common", otel[2],
            "--output-dir", adapter_dir,
        )
        print(build_result.rstrip(), flush=True)
        adapter = adapter_dir / "otel-context.jar"
        for jar, package in ((contract, "io/jjamtong/evidence/"), (adapter, "io/jjamtong/otelcontext/")):
            with ZipFile(jar) as archive:
                classes = [name for name in archive.namelist() if name.endswith(".class")]
                self.assertTrue(classes)
                for name in classes:
                    self.assertTrue(name == "module-info.class" or name.startswith(package), name)
                    self.assertNotIn("Test", name)
                    self.assertEqual(int.from_bytes(archive.read(name)[6:8], "big"), 61)
        return contract, adapter, *otel

    def app_jar(self, project, home, release, output, sources, dependencies=()):
        classes = output.parent / "classes"
        classes.mkdir(parents=True)
        source_root = output.parent / "sources"
        source_root.mkdir()
        for name, contents in sources.items():
            (source_root / name).write_text(contents, encoding="utf-8")
        command = [self.tool(home, "javac"), f"-J-Duser.home={project}", "--release", release,
                   "-Xlint:all", "-Werror", "-d", classes]
        if dependencies:
            command.extend(["-cp", os.pathsep.join(map(str, dependencies))])
        self.run_local(project, *command, *sorted(source_root.glob("*.java")))
        if "LocalJob.java" in sources:
            (classes / "demo/operation/UninstalledSpanProvider.class").unlink()
        manifest = output.parent / "manifest.mf"
        manifest.write_text("Manifest-Version: 1.0\nImplementation-Version: batch-1.0\n\n", encoding="ascii")
        self.run_local(project, self.tool(home, "jar"), "--create", "--file", output,
                       "--manifest", manifest, "-C", classes, ".")

    def exercise_layout(self, project, sdk, home, release, split):
        project.mkdir(parents=True)
        vendored = project / "lib"
        vendored.mkdir()
        for jar in sdk:
            shutil.copyfile(jar, vendored / jar.name)
        dependencies = tuple(vendored / jar.name for jar in sdk)
        self.assertEqual(list(map(digest, dependencies)), list(map(digest, sdk)))

        fixture = FIXTURE.read_text(encoding="utf-8")
        if split:
            main, operation = "dock.terminal.Command", "reorder-stock"
            relative = "tasks/repository/worker.jar"
            app = project / "cli/package/command.jar"
            original, alternate = project / "approved" / relative, project / "replacement" / relative
            for artifact, marker in ((original, "approved"), (alternate, "alternate")):
                self.app_jar(project, home, release, artifact, {"Rebalance.java": WORKER.replace("@ARTIFACT@", marker)})
            self.app_jar(project, home, release, app, {"LocalJob.java": fixture, "Command.java": SPLIT},
                         (*dependencies, original))
        else:
            main, operation = "marsh.cli.Export", "weekly-export"
            original, alternate = (project / label / "distribution/export.jar" for label in ("approved", "replacement"))
            for artifact, marker in ((original, "approved"), (alternate, "alternate")):
                self.app_jar(project, home, release, artifact,
                             {"LocalJob.java": fixture, "Export.java": SINGLE.replace("@ARTIFACT@", marker)},
                             dependencies)

        approved_hash, alternate_hash = digest(original), digest(alternate)
        self.assertNotEqual(approved_hash, alternate_hash)
        selected_config = project / "selected.properties"
        other_config = project / "other.properties"
        current_config = project / "current.properties"
        selected_config.write_text("context=propagate\n", encoding="ascii")
        other_config.write_text("context=off\n", encoding="ascii")
        current_config.write_text("context=current\n", encoding="ascii")
        for scenario, worker, runtime_hash, config, marker, build_status, config_status, analysis in (
            ("matched", original, approved_hash, selected_config, "approved", "MATCH", "MATCH", "MATCH"),
            ("wrong-build", alternate, alternate_hash, selected_config, "alternate", "MATCH", "MATCH", "MISMATCH"),
            ("wrong-config", original, approved_hash, other_config, "approved", "MATCH", "MISMATCH", "MISMATCH"),
            ("startup-mismatch", alternate, approved_hash, selected_config, "alternate", "MISMATCH", "MATCH", "MISMATCH"),
            ("denied-build", original, approved_hash, selected_config, "approved", "RESTRICTED", "MATCH", "UNKNOWN"),
            ("context-init-return", original, approved_hash, current_config, "approved", "MATCH", "MATCH", "MATCH"),
            ("context-init-throw", original, approved_hash, current_config, "approved", "MATCH", "MATCH", "MATCH"),
            ("silent", original, approved_hash, selected_config, "approved", None, None, None),
        ):
            with self.subTest(jdk=release, operation=operation, scenario=scenario):
                classpath = (app, worker, *dependencies) if split else (worker, *dependencies)
                entries_before = set(project.rglob("*")) if scenario == "silent" else None
                baseline_config = current_config if config == current_config else selected_config
                stdout = self.run_local(
                    project, self.tool(home, "java"), f"-Duser.home={project}", f"-Djava.io.tmpdir={project}",
                    "-cp", os.pathsep.join(str(path.relative_to(project)) for path in classpath),
                    main, scenario, worker, approved_hash, runtime_hash, baseline_config, config, marker,
                )
                if entries_before is not None:
                    self.assertEqual(stdout, "")
                    self.assertEqual(set(project.rglob("*")), entries_before)
                    print(f"JDK {release} {operation} scope denial: silent", flush=True)
                    continue
                header, *outcomes, build, telemetry, link = stdout.splitlines()
                self.assertEqual(header, f"{operation} {scenario}")
                expected_outcomes = {
                    "context-init-return": ("COMPLETED",), "context-init-throw": ("FAILED",),
                }.get(scenario, ("COMPLETED", "FAILED"))
                self.assertEqual(len(outcomes), len(expected_outcomes))
                for line, outcome in zip(outcomes, expected_outcomes):
                    self.assertRegex(line, rf"^  {outcome} [0-9]+ ns$")
                sources = "APPROVED_MANIFEST digest=ENTRY_CLASS_JAR" if build_status == "MATCH" else "- digest=-"
                self.assertEqual(build, f"  build={build_status} identity={sources}")
                self.assertEqual(telemetry, f"  config={config_status} selected=SELECTED_CONFIGURATION"
                                           " runtime=APPLICATION_CONFIGURATION")
                context = {other_config: "NOT_SUPPLIED", current_config: "READ_FAILED"}.get(config, "PROPAGATION_ONLY")
                self.assertEqual(link, f"  analysis={analysis} context={context}")
                print(f"JDK {release} {stdout.rstrip()}", flush=True)

    def test_local_operation_on_java_17_and_21(self):
        missing = [pin for pin in PINS if not os.environ.get(pin)]
        if missing:
            message = "Missing local test inputs: " + ", ".join(missing)
            if os.environ.get("JJAMTONG_REQUIRE_LOCAL_OPERATION") == "1":
                self.fail(message)
            self.skipTest(message)
        java17, java21, *provided = (Path(os.environ[pin]).resolve(strict=True) for pin in PINS)
        with TemporaryDirectory(prefix="sdk-local-operation-") as temporary:
            work = Path(temporary).resolve()
            self.test_env = {"PATH": os.defpath, "HOME": str(work), "TMPDIR": str(work)}
            if os.name == "nt":
                self.test_env.update(SystemRoot=os.environ["SystemRoot"], TEMP=str(work), TMP=str(work))
            otel = []
            for role, jar in zip(("api", "context", "common"), provided):
                with ZipFile(jar) as archive:
                    manifest = archive.read("META-INF/MANIFEST.MF").decode("utf-8")
                    self.assertIn("Bundle-SymbolicName: opentelemetry-" + role, manifest.splitlines())
                    self.assertIn("Implementation-Version: 1.66.0", manifest.splitlines())
                staged = work / ("opentelemetry-" + role + "-1.66.0.jar")
                shutil.copyfile(jar, staged)
                otel.append(staged)
            for version, home in (("17", java17), ("21", java21)):
                self.assertRegex(self.run_local(work, self.tool(home, "javac"), "-version"),
                                 rf"^javac {version}(?:\.|$)")
            sdk = self.build_products(work, java17, java21, otel)
            experiments = work / "experiments/sdk_local_operation"
            for release, home in (("17", java17), ("21", java21)):
                for split, layout in ((False, "flat project"), (True, "separate worker")):
                    self.exercise_layout(experiments / release / layout, sdk, home, release, split)


if __name__ == "__main__":
    unittest.main()
