"""Offline release checks, with the verifier outside the delivery directory."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "jjamtong/sdk/java/evidence-contract"
TOOL = ROOT / "jjamtong/tools/build_inventory/sdk_artifact_receipt.py"
JAR = "evidence-contract.jar"
RELEASE = "example:sdk/2.0+build"
REVISION = "f" * 40


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.cli = shutil.copyfile(SDK / "release.py", self.base / "trusted.py")
        self.folder = self.base / "incoming delivery"
        self.folder.mkdir()
        self.jar = self.folder / JAR
        self.installer = self.folder / TOOL.name
        self.manifest = self.folder / "release.json"
        self.jar.write_bytes(b"synthetic")
        self.installer.write_bytes(b"open('executed','w').close()")
        self.publish()

    def invoke(self, *args, status=None):
        result = subprocess.run([sys.executable, "-I", "-S", self.cli, *args],
                                cwd=self.folder, capture_output=True)
        if status:
            self.assertEqual(result.returncode, 1, result)
            self.assertEqual(result.stdout, b"")
            error = json.loads(result.stderr)
            self.assertEqual(error["status"], status, error)
            self.assertEqual(set(error), {"status", "reason"})
            self.assertNotIn(b"secret", result.stderr)
            self.assertNotIn(str(self.folder).encode(), result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(result.stderr, b"")
        return result.stdout

    def publish(self, revision=REVISION):
        data = self.invoke("describe", "--release-id", RELEASE, "--revision", revision)
        self.manifest.write_bytes(data)
        self.pin = sha256(data).hexdigest()

    def verify(self, status=None, release=RELEASE, jdk="21"):
        return self.invoke("verify", "--release-id", release, "--jdk", jdk,
                           "--sha256", self.pin, status=status)

    def test_no_execution_and_exact_distinct_digests(self):
        self.publish("a" * 64)
        self.pin = self.pin.upper()
        result = json.loads(self.verify())
        self.assertEqual(result["status"], "MATCHED")
        self.assertEqual(result["manifestSha256"], self.pin.lower())
        self.assertEqual(result["files"], {p.name: sha256(p.read_bytes()).hexdigest()
                                           for p in (self.jar, self.installer)})
        self.assertEqual(set(self.folder.iterdir()), {self.jar, self.installer, self.manifest})

    def test_file_substitution_or_loss(self):
        for path in self.jar, self.installer, self.manifest:
            original = path.read_bytes()
            path.write_bytes(b"secret")
            self.verify("MISMATCH")
            path.unlink()
            self.verify("UNKNOWN")
            path.write_bytes(original)

    def test_metadata_substitution_and_unsupported_input(self):
        original = json.loads(self.manifest.read_bytes())
        pin = self.pin
        for key, value, status in [
            ("revision", "c" * 40, None), ("releaseId", "different", "MISMATCH"),
            ("jdks", [17], "UNSUPPORTED"), ("format", "v2", "UNSUPPORTED"),
            ("revision", None, "UNKNOWN"), ("revision", "secret", "INVALID"),
            ("extra", "../secret", "MISMATCH"), ("jdks", [17.0, 21], "MISMATCH")
        ]:
            with self.subTest(key=key, value=value):
                data = (json.dumps({**original, key: value}, sort_keys=True,
                                   separators=(",", ":")) + "\n").encode()
                self.manifest.write_bytes(data)
                self.pin = pin
                self.verify("MISMATCH")
                if status:
                    self.pin = sha256(data).hexdigest()
                    self.verify(status)

    def test_approval_and_bounds(self):
        self.invoke("verify", status="UNKNOWN")
        self.invoke("verify", "--secret", status="INVALID")
        self.verify("MISMATCH", release="other")
        self.verify("UNSUPPORTED", jdk="25")
        self.manifest.write_bytes(b"x" * 4097)
        self.verify("INVALID")
        self.pin = "secret"
        self.verify("INVALID")

    def test_real_consumer(self):
        homes = [os.environ.get(f"JDK{version}_HOME") for version in (17, 21)]
        if not all(homes):
            self.skipTest("set JDK17_HOME and JDK21_HOME for real SDK consumption")
        source = self.base / "producer"
        shutil.copytree(SDK / "src", source / "src")
        shutil.copyfile(SDK / "build.py", source / "build.py")
        subprocess.run([sys.executable, "-I", source / "build.py", "--java-home", homes[0]],
                       cwd=source, check=True, capture_output=True)
        shutil.copyfile(source / "build" / JAR, self.jar)
        shutil.copyfile(TOOL, self.installer)
        shutil.rmtree(source)
        self.publish()
        for version, home in zip(("17", "21"), homes):
            with self.subTest(jdk=version):
                result = json.loads(self.verify(jdk=version))
                pin = result["files"][JAR]
                app = self.base / version / "app"
                lib = app / "lib"
                lib.mkdir(parents=True)
                shutil.copyfile(self.jar, lib / JAR)
                shutil.copyfile(ROOT / "experiments/sdk_jar_attach/Consumer.java", app / "Consumer.java")

                def run(tool, *args):
                    path = Path(home) / "bin" / (tool + ".exe" if os.name == "nt" else tool)
                    return subprocess.run([path, *args], cwd=app, check=True, capture_output=True,
                                          text=True).stdout

                self.assertRegex(run("java", "--version"), rf"^\S+ {version}\b")
                run("javac", "-cp", "lib/" + JAR, "-d", ".", "Consumer.java")
                output = run("java", "-cp", "." + os.pathsep + "lib/" + JAR,
                             "sample.attach.Consumer", pin)
                self.assertIn("loadedSha256=" + pin + "\n", output)
                self.assertIn("sdkStatus=UNRESOLVED\n", output)
