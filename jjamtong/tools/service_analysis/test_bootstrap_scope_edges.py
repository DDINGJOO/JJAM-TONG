"""Structural bootstrap binding regressions; fixtures are never executed."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from .test_application_discovery import JAVA_HOME, REPO


@unittest.skipUnless((JAVA_HOME / "bin" / "javac").is_file(), "JDK 21 required")
class BootstrapScopeEdgeTests(unittest.TestCase):
    def test_closed_block_shadow_does_not_poison_later_imported_run(self):
        records = self.collect({"Entry.java": """package scope;
import org.springframework.boot.SpringApplication;
class Entry { void start(String[] args) {
  { Object SpringApplication = new Object(); }
  SpringApplication.run(Entry.class, args);
}}"""})
        self.assertEqual(["CANDIDATE"], [record["status"] for record in records])

    def test_cyclic_source_ancestry_is_non_successful_without_crashing(self):
        records = self.collect({"Cycle.java": """package scope;
import static org.springframework.boot.SpringApplication.run;
class A extends B { void start(String[] args) { run(A.class, args); } }
class B extends A {}"""})
        self.assertEqual(["UNRESOLVED"], [record["status"] for record in records])

    def test_unknown_parent_is_not_proof_that_static_import_is_unshadowed(self):
        records = self.collect({"Entry.java": """package scope;
import static org.springframework.boot.SpringApplication.run;
class Entry extends MissingBase { void start(String[] args) { run(Entry.class, args); } }"""})
        self.assertEqual(["UNRESOLVED"], [record["status"] for record in records])

    def test_typed_and_fully_qualified_class_arrays_are_candidates(self):
        records = self.collect({"Entry.java": """package scope;
import org.springframework.boot.SpringApplication;
class Entry {
  static void parameter(java.lang.Class<?>[] types, String[] args) { SpringApplication.run(types, args); }
  static void literal(String[] args) { SpringApplication.run(new java.lang.Class<?>[] { Entry.class, Other.class }, args); }
}
class Other {}"""})
        self.assertEqual(["CANDIDATE", "CANDIDATE"], [record["status"] for record in records])

    def test_missing_imported_literal_does_not_match_unrelated_source_simple_name(self):
        records = self.collect({
            "Entry.java": """package scope;
import external.App;
import org.springframework.boot.SpringApplication;
class Entry { void start(String[] args) { SpringApplication.run(new Class<?>[] { App.class }, args); } }""",
            "Unrelated.java": "package unrelated; class App {}",
        })
        self.assertEqual(["UNRESOLVED"], [record["status"] for record in records])

    def collect(self, sources):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, source in sources.items():
                package = "unrelated" if name == "Unrelated.java" else "scope"
                target = root / "src/main/java" / package / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source, encoding="utf-8")
            output = root / "snapshot.json"
            run = subprocess.run(
                [sys.executable, "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
                 "--output", str(output), "--java-home", str(JAVA_HOME)],
                cwd=REPO, capture_output=True, text=True, timeout=80,
            )
            self.assertEqual(0, run.returncode, run.stderr[-2000:])
            return json.loads(output.read_text(encoding="utf-8"))["applicationDiscovery"]["records"]


if __name__ == "__main__":
    unittest.main()
