"""Exercise owner-side Gradle evaluation through the existing source API."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlencode
from urllib.request import urlopen

from jjamtong.tools.evidence_web.server import WorkspaceServer
from jjamtong.tools.service_analysis.live import LiveSourceWorkspace

REPO = Path(__file__).resolve().parents[1]
EXPORTER = REPO / "jjamtong/tools/build_inventory/export_gradle_source_evidence.init.gradle"
GRADLE = os.environ.get("JJAMTONG_TEST_GRADLE") or shutil.which("gradle")
JAVA_HOME = os.environ.get("JJAMTONG_TEST_JAVA_HOME") or os.environ.get("JAVA_HOME")
PRODUCER_TASK = ":jjamtongExportSourceEvidence"


def write(root, path, text):
    destination = root / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")


def run(*command, cwd=REPO, env=None, timeout=60):
    result = subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise AssertionError(f"{command[0]} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def git(root, *args):
    return run("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args, cwd=root).strip()


def controller(root, source_dir, package, route):
    annotation_dir = f"{source_dir}/org/springframework/web/bind/annotation"
    write(root, f"{annotation_dir}/RestController.java",
          "package org.springframework.web.bind.annotation; public @interface RestController {}\n")
    write(root, f"{annotation_dir}/GetMapping.java",
          "package org.springframework.web.bind.annotation; public @interface GetMapping { String value(); }\n")
    write(root, f"{source_dir}/{package}/ReportController.java", f"""package {package};
import org.springframework.web.bind.annotation.*;
@RestController public class ReportController {{
    @GetMapping("{route}")
    public String report() {{ return format(); }}
    private String format() {{ return "ready"; }}
}}
""")


def make_checkout(parent, *, relocated):
    name = "shipping" if relocated else "ledger"
    root = parent / name
    root.mkdir()
    write(root, ".gitignore", ".gradle/\nbuild/\n")
    if relocated:
        write(root, "settings.gradle", """rootProject.name = 'shipping'
include 'shipping-query', 'dispatch'
project(':shipping-query').projectDir = file('components/warehouse')
project(':shipping-query').buildFileName = 'rules.gradle'
""")
        write(root, "components/warehouse/rules.gradle", """import org.gradle.api.plugins.JavaPluginExtension

class WarehouseConvention implements Plugin<Project> {
    void apply(Project project) {
        project.pluginManager.apply('java')
        def extension = project.extensions.getByType(JavaPluginExtension)
        def variant = project.providers.gradleProperty('fixtureVariant').getOrElse('local')
        extension.sourceSets.create('reports') {
            java.setSrcDirs(["input/${variant}"])
        }
    }
}
apply plugin: WarehouseConvention
""")
        write(root, "dispatch/build.gradle", "plugins { id 'java' }\n")
        controller(root, "components/warehouse/input/release", "reports", "/shipment/release")
        controller(root, "components/warehouse/input/local", "reports", "/shipment/local")
        controller(root, "dispatch/src/main/java", "dispatch", "/dispatch")
        modules = [
            {"id": "shipment", "projectPath": ":shipping-query", "sourceSets": ["reports"]},
            {"id": "dispatch", "projectPath": ":dispatch", "sourceSets": ["main"]},
        ]
        routes = {"/shipment/release": "shipment", "/dispatch": "dispatch"}
    else:
        write(root, "settings.gradle", "rootProject.name = 'ledger'\n")
        write(root, "build.gradle", "plugins { id 'java' }\n")
        controller(root, "src/main/java", "ledger", "/ledger/report")
        modules = [{"id": "accounts", "projectPath": ":", "sourceSets": ["main"]}]
        routes = {"/ledger/report": "accounts"}

    repository = f"https://example.invalid/gradle-ci-fixtures/{name}"
    git(root, "init", "-q")
    git(root, "remote", "add", "origin", repository + ".git")
    git(root, "add", ".")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Gradle fixture")
    spec = {
        "repository": repository, "revision": git(root, "rev-parse", "HEAD"),
        "build": f"ci-{name}-1", "wrapperVersion": gradle_version(), "modules": modules,
    }
    return root, spec, routes


def gradle_version():
    lines = run(GRADLE, "--version", env={**os.environ, "JAVA_HOME": JAVA_HOME}).splitlines()
    return next(line.split()[1] for line in lines if line.startswith("Gradle "))


def produce(root, spec_json, parent, *, variant="release"):
    spec_path = parent / f"{root.name}-owner-input.json"
    output = parent / f"{root.name}-evidence.json"
    spec_path.write_text(spec_json, encoding="utf-8")
    run(GRADLE, "--offline", "--no-daemon", "--no-configuration-cache", "--init-script", str(EXPORTER),
        "-PjjamtongEvidenceSpec=" + str(spec_path), "-PjjamtongEvidenceOutput=" + str(output),
        "-PfixtureVariant=" + variant, PRODUCER_TASK, cwd=root,
        env={**os.environ, "JAVA_HOME": JAVA_HOME}, timeout=180)
    return output


def collect(root, evidence, output):
    run(
        sys.executable, "-B", "-m", "jjamtong.tools.project_analysis", "collect-gradle",
        "--gradle-evidence", str(evidence), "--checkout", str(root), "--java-home", JAVA_HOME,
        "--tenant", "gradle-ci-fixture", "--run-id", root.name + "-current", "--output", str(output),
        timeout=180,
    )
    return json.loads((output / "receipt.json").read_text(encoding="utf-8"))


@contextmanager
def source_api(workspace):
    routes = {f"/api/service/{name}": name for name in ("summary", "endpoints", "graph")}
    with WorkspaceServer(LiveSourceWorkspace(workspace), 0, routes=routes) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            def get(name, **params):
                with urlopen(f"http://127.0.0.1:{server.server_port}/api/service/{name}?" + urlencode(params),
                             timeout=5) as response:
                    return json.load(response)
            yield get
        finally:
            server.shutdown()
            worker.join(timeout=5)


@unittest.skipUnless(GRADLE and JAVA_HOME, "Set JJAMTONG_TEST_GRADLE and JJAMTONG_TEST_JAVA_HOME")
class GradleExportIntegrationTests(unittest.TestCase):
    def test_owner_evaluation_publishes_matching_commit_and_api_graph(self):
        for relocated in (False, True):
            with self.subTest(relocated=relocated), tempfile.TemporaryDirectory() as temp:
                parent = Path(temp).resolve()
                root, spec, expected = make_checkout(parent, relocated=relocated)
                evidence = produce(root, json.dumps(spec), parent)
                model = json.loads(evidence.read_text(encoding="utf-8"))["model"]
                self.assertEqual({key: model[key] for key in ("repository", "revision", "build")},
                                 {key: spec[key] for key in ("repository", "revision", "build")})
                if relocated:
                    query = next(module for module in model["modules"] if module["id"] == "shipment")
                    self.assertEqual((query["projectPath"], query["projectDir"], query["buildFileName"]),
                                     (":shipping-query", "components/warehouse", "rules.gradle"))

                output = parent / "analysis"
                receipt = collect(root, evidence, output)
                binding = receipt["gradleSourceEvidence"]
                self.assertEqual(binding["revision"], spec["revision"])
                with source_api(output / "workspace.json") as get:
                    self.assertEqual(get("summary")["service"]["revision"], binding["revision"])
                    routes = get("endpoints")["items"]
                    self.assertEqual({item["path"]: item["module"] for item in routes}, expected)
                    for route in routes:
                        graph = get("graph", method_id=route["handlerId"])
                        self.assertEqual(graph["snapshotIdentity"]["revision"], binding["revision"])
                        self.assertEqual({edge["source"] for edge in graph["edges"]}, {route["handlerId"]})
                        self.assertEqual({node["name"] for node in graph["methods"]}, {"report", "format"})
                self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_ambiguous_owner_selection_does_not_publish_evidence(self):
        for field in ('"sourceSets"', r'"\u0073ourceSets"'):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                parent = Path(temp).resolve()
                root, spec, _ = make_checkout(parent, relocated=False)
                serialized = json.dumps(spec).replace('"sourceSets":', f'{field}: ["missing"], "sourceSets":')
                with self.assertRaisesRegex(AssertionError, "Duplicate field in evidence spec: sourceSets"):
                    produce(root, serialized, parent)
                self.assertFalse((parent / f"{root.name}-evidence.json").exists())


if __name__ == "__main__":
    unittest.main()
