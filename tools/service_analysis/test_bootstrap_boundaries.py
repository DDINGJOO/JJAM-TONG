"""Independent invalid-input boundaries from review #127; no application runs."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from .test_application_discovery import JAVA_HOME, REPO


@unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "JDK 21 required")
class BootstrapBoundaryTests(unittest.TestCase):
    def test_argument_types_and_unrelated_unqualified_run_are_not_fabricated_candidates(self):
        # Author expectations from Java/Spring argument shapes before collector output.
        source = """package alternate;
import org.springframework.boot.SpringApplication;
class Startup {
  void start(String[] args) {
    SpringApplication.run(Startup.class, args);
    SpringApplication.run(Startup.class, "safe-source-only");
    SpringApplication.run(Startup.class, 1);
    SpringApplication.run(Startup.class, true);
    SpringApplication.run(Startup.class, new Object());
    SpringApplication.run(Startup.class, missingArguments);
  }
}
"""
        unrelated = """package alternate;
class Job {
  void execute() { run(Job.class, "unrelated"); }
  void run(Class<?> type, String input) {}
}
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = root / "src/main/java/alternate"
            sources.mkdir(parents=True)
            (sources / "Startup.java").write_text(source)
            (sources / "Job.java").write_text(unrelated)
            output = root / "snapshot.json"
            subprocess.run([str(REPO / ".local/storage-lab/venv/bin/python"), "-m", "tools.service_analysis.collect",
                            "--source", str(root), "--output", str(output), "--java-home", str(JAVA_HOME)],
                           cwd=REPO, check=True, capture_output=True, timeout=80)
            records = json.loads(output.read_text())["applicationDiscovery"]["records"]
        startup = [x for x in records if x["className"] == "alternate.Startup"]
        self.assertEqual(["CANDIDATE", "CANDIDATE", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED"],
                         [x["status"] for x in sorted(startup, key=lambda x: x["line"])])
        self.assertEqual([], [x for x in records if x["className"] == "alternate.Job"])


if __name__ == "__main__":
    unittest.main()
