"""Semantic counterexamples beyond the first overload extension oracle."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from .test_application_discovery import JAVA_HOME, REPO


@unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 required")
class BootstrapReviewEdgeTests(unittest.TestCase):
    def test_wrong_array_types_and_mixed_varargs_never_become_candidates(self):
        source = """package counterexample;
import org.springframework.boot.SpringApplication;
class Classifier {}
class Entry {
  void start(String[] args) {
    SpringApplication.run(Entry.class, args, "extra");
    SpringApplication.run(new Classifier[]{Entry.class}, args);
    Object[] disguised = new Class<?>[]{Entry.class};
    SpringApplication.run(disguised, args);
  }
}
"""
        records = self.collect({"Entry.java": source})
        self.assertEqual(3, len(records))
        self.assertTrue(all(x["status"] == "UNRESOLVED" for x in records), records)

    def test_static_import_does_not_replace_recursive_same_named_method(self):
        source = """package counterexample;
import static org.springframework.boot.SpringApplication.run;
class Recursive {
  static void run(Class<?> type, String[] args) {
    run(Recursive.class, args);
  }
}
"""
        records = self.collect({"Recursive.java": source})
        self.assertEqual(1, len(records))
        self.assertEqual("UNRESOLVED", records[0]["status"])

    def test_local_class_initializer_cannot_acquire_enclosing_method_owner(self):
        source = """package counterexample;
import org.springframework.boot.SpringApplication;
class LocalOwner {
  void outer(String[] args) {
    class Inner { Object context = SpringApplication.run(Inner.class, args); }
  }
}
"""
        records = self.collect({"LocalOwner.java": source})
        self.assertEqual(1, len(records))
        self.assertEqual(("UNSUPPORTED", None), (records[0]["status"], records[0]["ownerMethodId"]))

    def collect(self, sources):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "src/main/java/counterexample"
            package.mkdir(parents=True)
            for name, source in sources.items():
                (package / name).write_text(source, encoding="utf-8")
            output = root / "snapshot.json"
            run = subprocess.run([sys.executable, "-m", "jjamtong.tools.service_analysis.collect",
                                  "--source", str(root), "--output", str(output),
                                  "--java-home", str(JAVA_HOME)], cwd=REPO, capture_output=True, text=True, timeout=80)
            self.assertEqual(0, run.returncode, run.stderr[-2000:])
            return json.loads(output.read_text())["applicationDiscovery"]["records"]


if __name__ == "__main__":
    unittest.main()
