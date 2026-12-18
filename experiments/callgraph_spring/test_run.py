import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from experiments.callgraph_spring.run import REQUIRED_SPRING_JARS, dependency_jars, exact_selector
from experiments.callgraph_strategy.run import compile_probe, deterministic_jar


class SpringRunnerTest(unittest.TestCase):
    def test_exact_selector_requires_a_method_key(self):
        self.assertEqual("handle(I)I", exact_selector({"name": "handle", "descriptor": "(I)I"}))
        with self.assertRaises(ValueError):
            exact_selector({"name": "handle", "descriptor": "bad"})

    def test_dependency_directory_is_exact_and_finite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in REQUIRED_SPRING_JARS:
                (root / name).write_bytes(b"jar")
            self.assertEqual(sorted(REQUIRED_SPRING_JARS), [item.name for item in dependency_jars(root)])
            (root / "unexpected.jar").write_bytes(b"jar")
            with self.assertRaises(ValueError): dependency_jars(root)

    def test_probe_exact_method_root_and_default_main_policy(self):
        java_home = _java_home()
        if java_home is None:
            self.skipTest("JDK is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); source = root / "Example.java"; classes = root / "classes"; classes.mkdir()
            source.write_text("""package sample; public class Example {
              public static void main(String[] x) { helper(); }
              public static int handle(int x) { return helper() + x; }
              static int helper() { return 1; }
            }
            abstract class AbstractRoot { abstract int handle(int x); }
            class NativeRoot { native int handle(int x); }""", encoding="utf-8")
            built = subprocess.run([str(java_home / "bin/javac"), "--release", "17", "-d", str(classes), str(source)], capture_output=True, text=True)
            self.assertEqual(0, built.returncode, built.stderr)
            artifact = root / "fixture.jar"; deterministic_jar(classes, artifact)
            probe = root / "probe"; compile_probe(java_home, probe)
            base = [str(java_home / "bin/java"), "-Xmx1g", "-cp", os.pathsep.join((str(probe), "tools/java-call-analysis/target/dependency/*")), "StrategyProbe",
                    "--algorithm", "CHA", "--artifact", str(artifact), "--entrypoint", "sample.Example", "--include-package", "sample"]
            alternate = base[:base.index("--entrypoint")]
            exact = subprocess.run([*base, "--entrypoint-method", "handle(I)I"], capture_output=True, text=True)
            self.assertEqual(0, exact.returncode, exact.stderr)
            self.assertEqual("exact-method", json.loads(exact.stdout)["entrypointPolicy"]["kind"])
            main = subprocess.run(base, capture_output=True, text=True)
            self.assertEqual(0, main.returncode, main.stderr)
            policy = json.loads(main.stdout)["entrypointPolicy"]
            self.assertEqual("main", policy["kind"]); self.assertIsNone(policy["requestedSelector"])
            missing = subprocess.run([*base, "--entrypoint-method", "missing()V"], capture_output=True, text=True)
            self.assertNotEqual(0, missing.returncode)
            malformed = subprocess.run([*base, "--entrypoint-method", "not-a-selector"], capture_output=True, text=True)
            self.assertNotEqual(0, malformed.returncode)
            outside = subprocess.run([*alternate, "--entrypoint", "sample.Example", "--entrypoint-method", "handle(I)I", "--include-package", "other"], capture_output=True, text=True)
            self.assertNotEqual(0, outside.returncode)
            abstract = subprocess.run([*alternate, "--entrypoint", "sample.AbstractRoot", "--entrypoint-method", "handle(I)I", "--include-package", "sample"], capture_output=True, text=True)
            self.assertNotEqual(0, abstract.returncode)
            native = subprocess.run([*alternate, "--entrypoint", "sample.NativeRoot", "--entrypoint-method", "handle(I)I", "--include-package", "sample"], capture_output=True, text=True)
            self.assertNotEqual(0, native.returncode)


def _java_home():
    javac = shutil.which("javac")
    if not javac: return None
    return Path(javac).resolve().parent.parent


if __name__ == "__main__": unittest.main()
