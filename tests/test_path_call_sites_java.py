"""Exercise #380 across real offline Java publications and CLI processes."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tests.test_static_call_paths import (
    IDENTITY, KEY_FIELDS, MODULE, ROOT, JsonObject, OfflineJava, approval, canonical,
    dependencies, java_home, method, paths, settings, sha,
)


@dataclass
class Publication:
    path: Path
    allowed: JsonObject
    reports: dict[str, Path]
    worker_source: str
    lines: dict[str, list[int]]
    versions: dict[str, str]


def analysis_cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "jjamtong.tools.analysis_reuse", *args],
        cwd=ROOT, env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        capture_output=True, timeout=8,
    )


def publish(java, root, source_layout, package, split, versions):
    source = root / source_layout
    groups = {"Worker": "flow", "Gate": "spi", "GateImpl": "impl", "Finish": "store"}
    packages = {name: f"{package}.{group}" if split else package for name, group in groups.items()}
    owners = {name: f"{namespace}.{name}" for name, namespace in packages.items()}
    calls = {
        "integer": ("int first = Finish.save(value);", "int second = Finish.save(value + 1);"),
        "string": ('int other = Finish.save("sample");',),
    }
    units = {
        "Worker": "\n".join((
            "public class Worker {",
            "    public static void main(String[] args) { new Worker().work(new GateImpl(), 2); }",
            "    public int work(Gate gate, int value) {",
            *(f"        {call}" for overload in calls.values() for call in overload),
            "        return first + second + other + gate.close(value);",
            "    }",
            "}",
        )),
        "Gate": "public interface Gate { int close(int value); }",
        "GateImpl": "public class GateImpl implements Gate { public int close(int value) { return value; } }",
        "Finish": """public class Finish {
    public static int save(int value) { return value; }
    public static int save(String value) { return value.length(); }
}""",
    }
    imports = {"Worker": ("Gate", "GateImpl", "Finish"), "GateImpl": ("Gate",)}
    files = []
    worker_source = None
    lines = {}
    for name, unit in units.items():
        relative = owners[name].replace(".", "/") + ".java"
        file = source / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        header = [f"package {packages[name]};"]
        header.extend(f"import {owners[target]};" for target in imports.get(name, ())
                      if packages[target] != packages[name])
        content = "\n".join((*header, "", unit, ""))
        file.write_text(content, encoding="utf-8")
        files.append({"path": relative, "sha256": sha(file.read_bytes())})
        if name == "Worker":
            worker_source = relative
            source_lines = list(enumerate(content.splitlines(), 1))
            lines = {label: [number for number, line in source_lines if line.strip() in statements]
                     for label, statements in calls.items()}
    assert worker_source is not None
    if split:
        # An undisplayable sibling still contributes to the tree digest.
        extra = source / "ignored\tcopy\\archive" / "Notes.java"
        extra.parent.mkdir()
        extra.write_text("package example.other; class Notes {}\n", encoding="utf-8")
        files.append({"path": extra.relative_to(source).as_posix(), "sha256": sha(extra.read_bytes())})
    files.sort(key=lambda item: item["path"])

    classes = root / "classes"
    classes.mkdir()
    java.run("javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "--release", "17", "-d", classes,
             *(source / item["path"] for item in files))
    artifact = root / "application.jar"
    java.run("jar", "-J-XX:ActiveProcessorCount=2", "--create", "--file", artifact, "-C", classes, ".")
    identity = dict(IDENTITY, artifactSha256=sha(artifact.read_bytes()))
    source_hash = sha("".join(item["path"] + "\0" + item["sha256"] + "\n"
                              for item in files).encode())
    metadata = root / "metadata.json"
    metadata.write_bytes(canonical(dict(identity, sourceState="clean", sourceFiles=files)))
    scope = {"includePackage": package, "excludedPackages": [f"{package}.internal"]}
    entrypoint = method(owners["Worker"], "main", "([Ljava/lang/String;)V")
    config = settings(scope, entrypoint,
                      java.properties["java.version"], java.properties["java.vendor"], versions)
    publication = root / "publication.json"
    java.run("java", "-XX:ActiveProcessorCount=2", "-XX:+UseSerialGC", "-Xmx768m", "-cp", java.cp,
             "io.jjamtong.analysis.Main", "--source-root", source, "--artifact", artifact,
             "--metadata", metadata, "--module", MODULE, "--include-package", package,
             "--exclude-package", scope["excludedPackages"][0], "--entrypoint", owners["Worker"],
             "--output", publication)

    allowed = approval(publication, identity, source_hash, config)
    gate_descriptor = "L" + owners["Gate"].replace(".", "/") + ";"
    worker = method(owners["Worker"], "work", f"({gate_descriptor}I)I")
    integer = method(owners["Finish"], "save")
    string = method(owners["Finish"], "save", "(Ljava/lang/String;)I")
    implementation = method(owners["GateImpl"], "close")
    reports = {}
    for label, endpoints in {
        "integer": (entrypoint, integer), "string": (worker, string),
        "reverse": (integer, worker), "dispatch": (worker, implementation),
    }.items():
        start, end = ([endpoint[field] for field in KEY_FIELDS] for endpoint in endpoints)
        result = analysis_cli("call-paths", "--analysis", str(publication), "--approval", json.dumps(allowed),
                              "--from", *start, "--to", *end)
        if result.returncode or result.stderr:
            raise AssertionError(f"{label} call-paths failed: {result.stdout!r} {result.stderr!r}")
        report = root / f"{label}.json"
        report.write_bytes(result.stdout)
        reports[label] = report
    return Publication(publication, dict(allowed, sourceFiles=files), reports, worker_source, lines, versions)


class TestJavaPathCallSites(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home, runtime = java_home(), dependencies()
        if home is None or runtime is None:
            raise unittest.SkipTest("offline producer requires JDK 21 and approved analyzer JARs")
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        # macOS temporary paths can start with /var, an alias for /private/var.
        root = Path(temp.name).resolve()
        jars, versions = runtime
        java = OfflineJava(home, root, jars)
        cls.layouts = {
            "root": publish(java, root / "root", ".", "sample.inventory", False, versions),
            "nested": publish(java, root / "nested", "applications/ledger/sources",
                              "example.settlement", True, versions),
        }

    def sites(self, publication, report, analyzer="javaparser", *, allowed=None, edge=0):
        if allowed is None:
            allowed = publication.allowed
        result = analysis_cli("call-sites", "--analysis", str(publication.path), "--approval", json.dumps(allowed),
                              "--report", str(report), "--analyzer", analyzer,
                              "--path-index", "0", "--edge-index", str(edge))
        self.assertEqual(result.stderr, b"")
        return result.returncode, json.loads(result.stdout)

    def assert_provenance(self, result, publication, analyzer):
        self.assertEqual(result["observation"], "NOT_COLLECTED")
        self.assertEqual(result["analyzer"], analyzer)
        self.assertEqual(result["version"], publication.versions[analyzer])
        self.assertEqual(result["analysisSha256"], publication.allowed["analysisSha256"])
        serialized = json.dumps(result)
        for hidden in (str(publication.path.parent), "buildIdentity", "descriptor", '"module"', '"class"'):
            self.assertNotIn(hidden, serialized)

    def assert_rejected(self, outcome, *statuses):
        code, result = outcome
        self.assertEqual(code, 2, result)
        self.assertIn(result["status"], statuses, result)
        self.assertEqual(result["observation"], "NOT_COLLECTED")
        self.assertEqual(set(result), {"status", "reason", "observation"})

    def test_offline_producer_and_path_reports(self):
        first, second = (item.allowed["buildIdentity"] for item in self.layouts.values())
        self.assertEqual({field for field in first if first[field] != second[field]}, {"artifactSha256"})
        for layout, publication in self.layouts.items():
            with self.subTest(layout=layout):
                integer, string, reverse, dispatch = (
                    json.loads(publication.reports[label].read_bytes())
                    for label in ("integer", "string", "reverse", "dispatch")
                )
                int_path, = paths(integer, "javaparser")
                string_path, = paths(string, "javaparser")
                self.assertEqual(len(int_path["edges"]), 2)
                self.assertEqual(int_path["methods"][1], string_path["methods"][0])
                self.assertEqual(int_path["methods"][-1]["descriptor"], "(I)I")
                self.assertEqual(string_path["methods"][-1]["descriptor"], "(Ljava/lang/String;)I")
                self.assertEqual(paths(reverse, "javaparser"), [])
                self.assertEqual(paths(reverse, "wala"), [])
                self.assertEqual(paths(dispatch, "javaparser"), [])
                candidate, = paths(dispatch, "wala")
                self.assertEqual(candidate["methods"][0], int_path["methods"][1])
                self.assertTrue(candidate["methods"][1]["class"].endswith(".GateImpl"))
                self.assertEqual(candidate["edges"], [{"kind": "possible-call"}])
                self.assertEqual(len(publication.lines["integer"]), 2)
                self.assertEqual(len(publication.lines["string"]), 1)
                self.assertTrue(set(publication.lines["integer"]).isdisjoint(publication.lines["string"]))

    def test_renamed_directory_cannot_alias_approved_source(self):
        if os.sep != "/":
            self.skipTest("requires literal backslash in a file name")
        home, runtime = java_home(), dependencies()
        assert home is not None and runtime is not None
        jars, versions = runtime

        class MovedSource(OfflineJava):
            def run(self, program, *args):
                if "--source-root" in args:
                    root = Path(args[args.index("--source-root") + 1])
                    moved = root / "lab\\orders" / "Worker.java"
                    moved.parent.mkdir()
                    (root / "lab/orders/Worker.java").rename(moved)
                return super().run(program, *args)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            java = MovedSource(home, root, jars)
            # #371 must stop the unapproved tree before any path can be consumed.
            with self.assertRaisesRegex(AssertionError, "SOURCE_TREE_MISMATCH"):
                publish(java, root / "app", "src", "lab.orders", False, versions)

    def test_exact_lines_and_overload(self):
        for layout, publication in self.layouts.items():
            for label, edge in (("integer", 1), ("string", 0)):
                with self.subTest(layout=layout, overload=label):
                    code, result = self.sites(publication, publication.reports[label], edge=edge)
                    self.assertEqual((code, result["status"]), (0, "FOUND"), result)
                    self.assertEqual(result["locations"], [
                        {"source": publication.worker_source, "line": line} for line in publication.lines[label]
                    ])
                    self.assert_provenance(result, publication, "javaparser")

    def test_reverse_and_wala_dispatch(self):
        for layout, publication in self.layouts.items():
            with self.subTest(layout=layout, case="reverse"):
                self.assert_rejected(self.sites(publication, publication.reports["reverse"]),
                                     "UNKNOWN")
            with self.subTest(layout=layout, case="forged reverse overload"):
                report = publication.reports["string"]
                reversed_report = json.loads(report.read_bytes())
                route, = paths(reversed_report, "javaparser")
                route["methods"].reverse()
                changed_report = report.with_name("reversed-overload.json")
                changed_report.write_bytes(canonical(reversed_report))
                self.assert_rejected(self.sites(publication, changed_report), "MISMATCH")
            with self.subTest(layout=layout, case="dispatch"):
                code, result = self.sites(publication, publication.reports["dispatch"], "wala")
                self.assertEqual((code, result["status"], result["reason"]),
                                 (0, "UNKNOWN", "NO_SOURCE_LOCATION"), result)
                self.assertEqual(result["locations"], [])
                self.assert_provenance(result, publication, "wala")

    def test_other_build_and_report_binding(self):
        for layout, other_layout in (("root", "nested"), ("nested", "root")):
            current, other = self.layouts[layout], self.layouts[other_layout]
            report = current.reports["integer"]
            for field in ("analysisSha256", "buildIdentity", "configSha256", "scope"):
                with self.subTest(layout=layout, cross_build_field=field):
                    swapped = dict(current.allowed, **{field: other.allowed[field]})
                    self.assert_rejected(self.sites(current, report, allowed=swapped), "MISMATCH")
            with self.subTest(layout=layout, case="other build source tree"):
                swapped = dict(current.allowed, sourceTreeSha256=other.allowed["sourceTreeSha256"],
                               sourceFiles=other.allowed["sourceFiles"])
                self.assert_rejected(self.sites(current, report, allowed=swapped), "MISMATCH")
            with self.subTest(layout=layout, case="source approval fails tree binding"):
                swapped = dict(current.allowed, sourceFiles=other.allowed["sourceFiles"])
                self.assert_rejected(self.sites(current, report, allowed=swapped), "MISMATCH")
            with self.subTest(layout=layout, case="other build report"):
                self.assert_rejected(self.sites(current, other.reports["integer"]), "MISMATCH")
            with self.subTest(layout=layout, case="tampered report provenance"):
                tampered = json.loads(report.read_bytes())
                tampered["provenance"]["configSha256"] = other.allowed["configSha256"]
                changed_report = report.with_name("tampered.json")
                changed_report.write_bytes(canonical(tampered))
                self.assert_rejected(self.sites(current, changed_report), "MISMATCH")


if __name__ == "__main__":
    unittest.main()
