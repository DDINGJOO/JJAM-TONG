"""Exercise startup evidence in real Java apps against SDK JARs built from source."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Union
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT = ROOT / "experiments/sdk_startup_build"
SDK = ROOT / "jjamtong/sdk/java"
IDENTITY_FIELDS = ("repository", "revision", "build", "module", "artifactSha256")
PIN_NAMES = ("JDK21_HOME", "OTEL_API", "OTEL_CONTEXT", "OTEL_COMMON")


def _fixture_checkout(root: Path, repository: str) -> str:
    """Commit the synthetic sources only inside the disposable experiment."""
    def git(*args: str) -> str:
        env = dict(PATH=os.defpath, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.run(
            ["git", "-c", "user.name=Startup Fixture", "-c", "user.email=app@example.invalid", *args],
            env=env, cwd=root, check=True, text=True, capture_output=True, timeout=10,
        ).stdout.strip()

    git("init", "--quiet", "--template=")
    git("remote", "add", "origin", repository + ".git")
    git("add", "--", ".")
    git("commit", "-qm", "Synthetic application sources")
    return git("rev-parse", "HEAD")


class StartupBuildTest(unittest.TestCase):
    def run_local(self, command: list[Union[str, Path]]) -> str:
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull)
        process = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, timeout=45)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(process.stderr, "")
        return process.stdout.strip()

    def compile_java(self, sources: list[Path], output: Path, release: str,
                     dependencies: tuple[Path, ...] = ()) -> None:
        output.mkdir(parents=True)
        command: list[Union[str, Path]] = [self.java_home / "bin/javac", "--release", release,
                                     "-Xlint:all", "-Werror", "-d", output]
        if dependencies:
            command.extend(["-cp", os.pathsep.join(map(str, dependencies))])
        self.run_local([*command, *sources])

    def make_jar(self, output: Path, classes: Path) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        self.run_local([self.java_home / "bin/jar", "--create", "--file", output, "-C", classes, "."])

    def build_sdk(self, work: Path, otel: tuple[Path, ...]) -> tuple[Path, ...]:
        contract = work / "evidence-contract.jar"
        adapter = work / "otel-context.jar"
        contract_classes = work / "contract-classes"
        adapter_classes = work / "adapter-classes"
        self.compile_java(sorted((SDK / "evidence-contract/src/main/java").rglob("*.java")),
                          contract_classes, "17")
        self.make_jar(contract, contract_classes)
        self.compile_java(sorted((SDK / "otel-context/src/main/java").rglob("*.java")),
                          adapter_classes, "17", (contract, *otel))
        self.make_jar(adapter, adapter_classes)
        return contract, adapter, *otel

    def startup(self, classpath: tuple[Path, ...], main: str, scenario: str, approved: Path,
                identity: dict[str, str], status: str, reason: str, limit: int,
                *extra: Path) -> None:
        actual = self.run_local([
            self.java_home / "bin/java", "-cp", os.pathsep.join(map(str, classpath)), main,
            scenario, approved, str(limit), *(identity[key] for key in IDENTITY_FIELDS), *extra,
        ])
        runtime = "linked" if status == "MATCH" else "absent"
        otel = "CONTEXT_AVAILABLE" if status == "MATCH" else "UNRESOLVED"
        self.assertEqual(actual, f"startup={status} reason={reason} runtime={runtime} otel={otel}")
        print(f"startup {main} {scenario} {actual}", flush=True)

    def exercise_layout(self, work: Path, layout: str, source_root: str, main: str,
                        module: str, artifact: str, sdk: tuple[Path, ...]) -> None:
        root = work / layout
        shutil.copytree(EXPERIMENT / layout, root)
        (root / ".gitignore").write_text("/build-output/\n", encoding="utf-8")
        manifest_path = "build-output/approved.json"
        modules: list[dict[str, object]] = [{
            "id": module, "sourceRoots": [source_root], "artifact": artifact,
            "buildManifest": manifest_path, "includePackage": main.rpartition(".")[0],
        }]
        if layout == "station":
            auxiliary = root / "components/ledger/source/records"
            auxiliary.mkdir(parents=True)
            (auxiliary / "Ledger.java").write_text(
                "package records; public final class Ledger {}\n", encoding="utf-8")
            modules.insert(0, {"id": "ledger", "sourceRoots": ["components/ledger/source"]})
        repository = f"https://example.invalid/startup/{layout}"
        revision = _fixture_checkout(root, repository)

        approved = root / artifact
        classes = root / "build-output/classes"
        self.compile_java(sorted((root / source_root).rglob("*.java")), classes, "21", sdk)
        self.make_jar(approved, classes)
        config = work / f"{layout}-project.json"
        config.write_text(json.dumps({
            "schema": "jjamtong.project-analysis.v1", "sourceRoot": str(root),
            "javaHome": str(self.java_home), "tenant": "startup-local", "modules": modules,
        }), encoding="utf-8")
        build = "approved-startup"
        receipt = json.loads(self.run_local([
            sys.executable, "-B", "-m", "jjamtong.tools.project_analysis", "record-build",
            "--project", config, "--module", module, "--build-id", build,
        ]))
        manifest = json.loads((root / manifest_path).read_text(encoding="utf-8"))
        identity: dict[str, str] = {key: manifest[key] for key in IDENTITY_FIELDS}
        original = approved.read_bytes()
        self.assertEqual(identity, {
            "repository": repository, "revision": revision, "build": build, "module": module,
            "artifactSha256": sha256(original).hexdigest(),
        })
        self.assertEqual(receipt["buildIdentity"], identity)
        self.assertEqual(manifest["sourceRoots"], [source_root])
        self.assertEqual(manifest["sourceState"], "clean")
        self.assertEqual(self.run_local(["git", "-C", root, "status", "--porcelain"]), "")

        limit = len(original)
        self.startup((approved, *sdk), main, "approved", approved, identity, "MATCH", "VERIFIED", limit)

        different = approved.parent / "alternate" / approved.name
        different.parent.mkdir()
        shutil.copyfile(approved, different)
        self.startup((different, *sdk), main, "relocated-copy", approved, identity,
                     "MISMATCH", "LOCATION_MISMATCH", limit)
        with ZipFile(different, "a") as jar:
            jar.writestr("synthetic-alternate.txt", "different application JAR")
        # A short limit distinguishes location rejection from a size-limit result.
        self.startup((different, *sdk), main, "different-jar", approved, identity,
                     "MISMATCH", "LOCATION_MISMATCH", 1)
        self.assertEqual(approved.read_bytes(), original)
        outer = approved.parent / "outer.jar"
        with ZipFile(outer, "w") as jar:
            jar.write(approved, "lib/app.jar")
        self.startup((approved, *sdk), main, "nested-jar", approved, identity,
                     "UNSUPPORTED", "LOADER", limit, outer)
        for scenario, source, status, reason, byte_limit in (
            ("denied", approved, "RESTRICTED", "READ_DENIED", limit),
            ("custom-loader", approved, "UNSUPPORTED", "LOADER", limit),
            ("directory", classes, "UNSUPPORTED", "SOURCE_FORMAT", limit),
            ("missing-approval", approved, "UNKNOWN", "MISSING_APPROVAL", limit),
            ("missing-source", approved, "UNKNOWN", "MISSING_SOURCE", limit),
            ("byte-limit", approved, "PARTIAL", "BYTE_LIMIT", limit - 1),
            ("read-interrupted", approved, "PARTIAL", "READ_INCOMPLETE", limit),
        ):
            with self.subTest(scenario=scenario):
                self.startup((source, *sdk), main, scenario, approved, identity, status, reason, byte_limit)

        with ZipFile(approved, "a") as jar:
            jar.writestr("synthetic-alternate.txt", "changed approved bytes")
        self.startup(
            (approved, *sdk), main, "altered-approved", approved, identity, "MISMATCH",
            "DIGEST_MISMATCH", approved.stat().st_size)
        self.startup((approved, *sdk), main, "read-unavailable", approved, identity,
                     "PARTIAL", "READ_INCOMPLETE", limit)

    def test_startup_build_and_otel_capture(self) -> None:
        if not all(name in os.environ for name in PIN_NAMES):
            self.skipTest("Set JDK21_HOME and OTEL_API, OTEL_CONTEXT, OTEL_COMMON to run the offline integration.")
        pins = tuple(Path(os.environ[name]).resolve(strict=True) for name in PIN_NAMES)
        self.java_home, *otel = pins
        self.assertRegex(self.run_local([self.java_home / "bin/javac", "-version"]), r"^javac 21(?:\.|$)")
        with TemporaryDirectory(prefix="startup-test-", dir=EXPERIMENT) as temporary:
            work = Path(temporary).resolve()
            sdk = self.build_sdk(work, tuple(otel))
            harness = work / "harness-classes"
            self.compile_java([EXPERIMENT / "StartupBuildApp.java"], harness, "21", sdk)
            self.make_jar(work / "startup-demo.jar", harness)
            for layout, source_root, main, module, artifact in (
                ("river", "launch/java", "sample.ford.FordStart", "ford", "build-output/ford.jar"),
                ("station", "components/gateway/src/app", "org.example.dispatch.Dispatch",
                 "dispatch-gateway", "build-output/distribution/gateway.jar"),
            ):
                with self.subTest(layout=layout):
                    self.exercise_layout(work, layout, source_root, main, module, artifact,
                                         (*sdk, work / "startup-demo.jar"))


if __name__ == "__main__":
    unittest.main()
