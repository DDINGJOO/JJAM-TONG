"""Exercise the documented CLI with offline Java producer evidence."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import BytesIO, StringIO, TextIOWrapper
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unicodedata import normalize
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from experiments.static_call_cycles.prepare import runtime
from experiments.static_call_map.prepare import publish
from jjamtong.tools.build_inventory.evaluated_gradle import _project_path
from jjamtong.tools.method_evidence.declaration_lookup import lookup_declaration_from_source
from jjamtong.tools.method_evidence.evidence import MAX_BYTES, approve_source_display, create_index, file_digest
from tests.test_static_call_paths import KEY_FIELDS, ROOT, OfflineJava, canonical, sha

LAUNCHER = Path("jjamtong/tools/method_evidence/run_static_call_map.sh")


class FixtureJava(OfflineJava):
    def run(self, program, *args):
        # Short fixture processes do not benefit from higher-tier JIT compilation.
        prefix = "" if program == "java" else "-J"
        return super().run(program, f"{prefix}-XX:TieredStopAtLevel=1", *args)


class StaticCallMapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory(prefix="static-call-map-")
        cls.addClassCleanup(temporary.cleanup)
        workspace = Path(temporary.name)
        offline = runtime()
        if offline is None:
            raise AssertionError("JDK 21 and the pinned analyzer jars are required")
        home, jars, cls.versions = offline
        java = FixtureJava(home, workspace, jars)
        cls.java = java
        # This setup analyzes six JARs after compiling the shared Java analyzer.
        java.deadline = monotonic() + 120
        cls.java_version = java.properties["java.version"]
        cls.fixtures = {layout: (publish(java, layout), publish(java, layout, replacement=True))
                        for layout in ("flat", "nested")}
        extra_members = (
            "    static int boundaryCaller() {",
            "        return 1 + start(); } static void boundaryNeighbor() {}",
            "    static int compact(int marker) { return start(); } static void compact() {}",
            "    static void atCallLimit() {",
            "        start(); start();",
            *("        start();" for _ in range(19)),
            "    }",
            "    static void distinctTargets() {",
            "        " + "start(); " * 20 + "idle();",
            "        start();",
            "    }",
        )
        cls.moved = {layout: publish(java, layout, moved=True, extra_members=extra_members)
                     for layout in cls.fixtures}
        cls.indexes_without_inventory = {}

        cls.consumer = workspace / "consumer"
        cls.copy_product(cls.consumer)
        paths = [cls.consumer, *cls.consumer.rglob("*")]
        cls.addClassCleanup(cls.restore_permissions, paths)
        for path in paths:
            path.chmod(0o500 if path.is_dir() else 0o400)
        cls.before = cls.snapshot(cls.consumer)
        cls.addClassCleanup(cls.verify_consumer_unchanged)

    @staticmethod
    def copy_product(consumer):
        for package in map(Path, ("jjamtong/tools/method_evidence", "jjamtong/platform/evidence",
                                  "jjamtong/tools/build_inventory", "jjamtong/packages/contracts")):
            target = consumer / package
            target.mkdir(parents=True)
            for source in (ROOT / package).glob("*.py"):
                shutil.copyfile(source, target / source.name)
        shutil.copyfile(ROOT / LAUNCHER, consumer / LAUNCHER)

    @classmethod
    def restore_permissions(cls, paths):
        for path in paths:
            path.chmod(0o700 if path.is_dir() else 0o600)

    @staticmethod
    def snapshot(directory):
        return {path.relative_to(directory): file_digest(path) if path.is_file() else None
                for path in directory.rglob("*")}

    @classmethod
    def verify_consumer_unchanged(cls):
        if cls.snapshot(cls.consumer) != cls.before:
            raise AssertionError("consumer changed the isolated product checkout")

    @staticmethod
    def arguments(approval, method):
        args = []
        if method is not None:
            args += ["--method", *(method[key] for key in KEY_FIELDS)]
        if approval is not None:
            args += ["--approval", json.dumps(approval)]
        return args

    def invoke(self, data, approval, method, *extra, consumer=None, cache=None, bytecode="environment", withhold=()):
        if bytecode == "launcher":
            args = ["sh", str(LAUNCHER)]
        else:
            flags = ["-B"] if bytecode == "flag" else []
            args = [sys.executable, *flags, "-m", "jjamtong.tools.method_evidence.static_call_map"]
        args += self.arguments(approval, method)
        environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
        if bytecode == "environment":
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
        if cache is not None:
            environment["PYTHONPYCACHEPREFIX"] = str(cache)
        result = subprocess.run([*args, *extra], input=data, cwd=consumer or self.consumer, capture_output=True,
                                timeout=12, env=environment)
        return self.read_outcome(result.returncode, result.stdout, result.stderr, withhold)

    def invoke_in_process(self, data, approval, method, *, withhold=()):
        # Run the same CLI entry point for mutation matrices without restarting Python for each row.
        from jjamtong.tools.method_evidence.static_call_map import main

        with TextIOWrapper(BytesIO(data), encoding="utf-8") as stdin, StringIO() as stdout, StringIO() as stderr:
            with patch.object(sys, "stdin", stdin), redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(self.arguments(approval, method))
            return self.read_outcome(code, stdout.getvalue().encode(), stderr.getvalue().encode(), withhold)

    def read_outcome(self, code, stdout, stderr, withhold):
        self.assertEqual(stderr, b"")
        for marker in withhold:
            self.assertNotIn(marker, stdout)
        return code, json.loads(stdout)

    def assert_refusal(self, outcome, status, reason):
        self.assertEqual(outcome, (2, {"status": status, "reason": reason, "observation": "NOT_COLLECTED"}))

    def repin(self, index, fixture, *, recompute_config=True):
        if recompute_config:
            index["configSha256"] = sha(canonical(index["config"]))
        index["indexSha256"] = sha(canonical({key: value for key, value in index.items() if key != "indexSha256"}))
        return canonical(index), dict(fixture.approval, indexSha256=index["indexSha256"])

    def assert_location(self, location, expected, kind):
        source, line = expected
        self.assertEqual(location, {"status": "MATCHED", "source": source, "line": line,
                                    "pathBasis": "source-root", "lineKind": kind})

    def publish_without_inventory(self, fixture, *, analysis=None):
        if analysis is None and fixture.artifact in self.indexes_without_inventory:
            return self.indexes_without_inventory[fixture.artifact]
        manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
        index = create_index(fixture.analysis if analysis is None else analysis, manifest,
                             fixture.artifact, fixture.source_root, fixture.approval["analysisRunId"],
                             approved_source_paths=fixture.index["input"]["displaySourcePaths"])
        approved_digest = sha(canonical({key: value for key, value in index.items() if key != "indexSha256"}))
        self.assertEqual(index["indexSha256"], approved_digest)
        publication = index, dict(fixture.approval, indexSha256=approved_digest)
        if analysis is None:
            self.indexes_without_inventory[fixture.artifact] = publication
        return publication

    def test_direct_calls_and_overloads_from_merged_analyzer_in_two_layouts(self):
        self.assertRegex(self.java_version, r"^21(?:[.+-]|$)")
        self.assertFalse((self.consumer / "experiments").exists())
        for layout, pair in self.fixtures.items():
            for fixture in pair:
                with self.subTest(layout=layout, target=fixture.target):
                    data, approval = self.publish_without_inventory(fixture)
                    analysis = fixture.analysis
                    self.assertEqual(data["staticEvidence"], analysis["tools"])
                    self.assertEqual(data["input"], dict(analysis["input"],
                                                        displaySourcePaths=fixture.index["input"]["displaySourcePaths"],
                                                        sourcePathPolicy="verified-source-labels-v3"))
                    self.assertEqual(data["input"]["artifactSha256"], file_digest(fixture.artifact))
                    self.assertNotIn("sourceFiles", analysis["input"])
                    self.assertEqual(data["provenance"]["javaVersion"], self.java_version)
                    parser = analysis["tools"]["javaparser"]
                    self.assertTrue(any(method["name"] == fixture.target["name"]
                                        and method["class"] == fixture.target["class"]
                                        and method["descriptor"] != fixture.target["descriptor"]
                                        for method in parser["methods"]))
                    self.assertEqual(set(approval), {"buildIdentity", "analysisRunId", "indexSha256"})
                    code, result = self.invoke(canonical(data), approval, fixture.entry)
                    self.assertEqual(code, 0, result)
                    self.assertEqual((result["status"], result["observation"], result["reasons"]),
                                     ("FOUND", "NOT_COLLECTED", []))
                    self.assertEqual(result["entry"], fixture.entry)
                    self.assertEqual(result["provenance"], {
                        **approval, "analyzer": "javaparser",
                        "analyzerVersion": self.versions["javaparser"],
                        "adapterVersion": analysis["provenance"]["adapterVersion"], "configSha256": data["configSha256"],
                        "sourceTreeSha256": analysis["input"]["sourceTreeSha256"],
                    })
                    (call,) = result["calls"]
                    self.assertEqual((call["target"], call["kind"]), (fixture.target, "declared-call"))
                    self.assert_location(call["callSite"], fixture.call_site, "call-site")
                    self.assert_location(call["declaration"], fixture.target_location, "declaration")
                    self.assertEqual(result["entryDeclaration"]["source"], fixture.call_site[0])
                    self.assertNotEqual(call["callSite"]["line"], call["declaration"]["line"])
                    self.assertNotIn(str(fixture.artifact.parent), json.dumps(result))
                    self.assertNotIn("return", json.dumps(result))
            self.assertNotEqual(pair[0].target["descriptor"], pair[1].target["descriptor"])
        self.assertNotEqual(self.fixtures["nested"][0].call_site[0], self.fixtures["nested"][0].target_location[0])
        self.assertEqual(self.fixtures["nested"][0].call_site[0],
                         "generated (local)/build[release]+assets/Runner.java")
        self.assertEqual(self.fixtures["nested"][0].analysis["metadata"]["repository"],
                         "https://code.example.org:8443/finance/tools/call-map")
        self.assertEqual(self.fixtures["nested"][0].analysis["metadata"]["build"], "release/2026.01")
        self.assertEqual(self.fixtures["nested"][0].analysis["metadata"]["module"], ":회계:Order Processing")
        decomposed = self.fixtures["flat"][0].call_site[0]
        self.assertEqual(decomposed, "cafe\u0301 generated v2/Relay.java")
        self.assertNotEqual(decomposed, normalize("NFC", decomposed))
        self.assertEqual(self.fixtures["flat"][0].analysis["metadata"]["module"], ":")

    def test_gradle_root_module_requires_exact_approval(self):
        fixture = self.fixtures["flat"][0]
        data = canonical(fixture.index)
        self.assertEqual(fixture.approval["buildIdentity"]["module"], ":")
        other_module = "root/project"
        approval = dict(fixture.approval, buildIdentity=dict(fixture.approval["buildIdentity"], module=other_module))
        self.assert_refusal(self.invoke(data, approval, fixture.entry), "MISMATCH", "METHOD_MODULE_MISMATCH")
        self.assert_refusal(self.invoke(data, approval, dict(fixture.entry, module=other_module)),
                            "MISMATCH", "BUILD_IDENTITY_MISMATCH")

    def test_produced_gradle_module_punctuation_survives_publication_and_exact_approval(self):
        self.java.deadline = monotonic() + 45
        for layout, module, unapproved in (
            ("flat", ":ledger@nightly", ":ledger-nightly"),
            ("nested", ":shipping:Rates ~ daily", ":shipping:Rates ~  daily"),
        ):
            with self.subTest(layout=layout, module=module):
                self.assertEqual(_project_path(module), module)
                fixture = publish(self.java, layout, module_override=module)
                self.assertEqual(fixture.analysis["module"], module)
                data = canonical(fixture.index)
                code, result = self.invoke(data, fixture.approval, fixture.entry)
                self.assertEqual((code, result["status"], result["observation"]), (0, "FOUND", "NOT_COLLECTED"))
                self.assertEqual(result["entry"], fixture.entry)
                self.assertEqual({field: result["provenance"][field] for field in fixture.approval}, fixture.approval)
                (call,) = result["calls"]
                self.assertEqual(call["target"], fixture.target)
                self.assert_location(call["callSite"], fixture.call_site, "call-site")
                self.assert_location(call["declaration"], fixture.target_location, "declaration")
                other_build = dict(fixture.approval["buildIdentity"], module=unapproved)
                other_approval = dict(fixture.approval, buildIdentity=other_build)
                self.assert_refusal(self.invoke(data, other_approval, dict(fixture.entry, module=unapproved)),
                                    "MISMATCH", "BUILD_IDENTITY_MISMATCH")

    def test_spaced_build_label_is_displayed_and_matched_exactly(self):
        fixture = self.fixtures["flat"][0]
        data = canonical(fixture.index)
        build = fixture.approval["buildIdentity"]
        self.assertEqual(fixture.analysis["metadata"]["build"], "release candidate 1")
        code, result = self.invoke(data, fixture.approval, fixture.entry)
        self.assertEqual((code, result["status"]), (0, "FOUND"), result)
        self.assertEqual(result["provenance"]["buildIdentity"], build)
        self.assertEqual(result["provenance"]["indexSha256"], fixture.approval["indexSha256"])
        altered = dict(fixture.approval, buildIdentity=dict(build, build="release  candidate 1"))
        self.assert_refusal(self.invoke(data, altered, fixture.entry), "MISMATCH", "BUILD_IDENTITY_MISMATCH")

    def test_produced_gradle_module_with_source_statement_is_refused(self):
        self.java.deadline = monotonic() + 45
        for layout, (original, _) in self.fixtures.items():
            with self.subTest(layout=layout):
                path, line = original.call_site
                statement = (original.source_root / path).read_text(encoding="utf-8").splitlines()[line - 1].strip()
                module = f":{layout}:{statement}"
                self.assertEqual(_project_path(module), module)
                fixture = publish(self.java, layout, moved=True, module_override=module, legacy_index=True)
                self.assertEqual(fixture.analysis["module"], module)
                self.assertEqual(fixture.index["buildIdentity"], fixture.approval["buildIdentity"])
                self.assertEqual(fixture.index["indexSha256"], fixture.approval["indexSha256"])
                self.assert_refusal(self.invoke(canonical(fixture.index), fixture.approval, fixture.entry,
                                                withhold=(json.dumps(statement)[1:-1].encode(),)),
                                    "UNSUPPORTED", "INVALID_METHOD_KEY")

                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                with self.assertRaisesRegex(ValueError, "^Invalid source-navigation module$"):
                    create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                 fixture.approval["analysisRunId"],
                                 approved_source_paths=[row["path"] for row in manifest["sourceFiles"]])

    def test_source_statement_is_rejected_at_publication_and_by_the_cli(self):
        for layout, (fixture, _) in self.fixtures.items():
            with self.subTest(layout=layout):
                path, line = fixture.call_site
                statement = (fixture.source_root / path).read_text(encoding="utf-8").splitlines()[line - 1].strip()
                self.assertTrue(statement.startswith("return ") and statement.endswith(";"))
                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                manifest["build"] = statement
                analysis = deepcopy(fixture.analysis)
                analysis["metadata"]["build"] = statement
                with self.assertRaisesRegex(ValueError, "Invalid source-navigation build label"):
                    create_index(analysis, manifest, fixture.artifact, fixture.source_root,
                                 fixture.approval["analysisRunId"], include_source_files=True)

                index = deepcopy(fixture.index)
                index["buildIdentity"]["build"] = statement
                data, approval = self.repin(index, fixture)
                approval["buildIdentity"] = index["buildIdentity"]
                self.assert_refusal(self.invoke(data, approval, fixture.entry, withhold=(statement.encode(),)),
                                    "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_produced_source_lines_that_fit_build_and_module_grammars_are_withheld(self):
        self.java.deadline = monotonic() + 60
        for layout, variable in (("flat", "queuedUnits"), ("nested", "balanceDue")):
            statement = "return " + variable
            members = (
                f"    static int reserved(int {variable}) {{",
                f"        {statement}",
                "          ;",
                "    }",
            )
            if layout == "flat":
                overrides = {"build_override": statement}
                field, label = "build", statement
            else:
                overrides = {"module_override": ":rates:" + statement}
                field, label = "module", _project_path(overrides["module_override"])
            with self.subTest(layout=layout, field=field):
                fixture = publish(self.java, layout, replacement=True, extra_members=members, legacy_index=True,
                                  **overrides)
                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                self.assertEqual(fixture.analysis["metadata"][field], label)
                self.assertEqual(fixture.analysis["input"]["artifactSha256"], file_digest(fixture.artifact))
                self.assertEqual(fixture.analysis["input"]["metadataInputSha256"],
                                 file_digest(fixture.artifact.with_name("manifest.json")))
                self.assertIn(members[1], (fixture.source_root / fixture.call_site[0]).read_text().splitlines())
                self.assertEqual(fixture.approval["buildIdentity"][field], label)
                self.assertNotIn("sourceDisplay", fixture.index)
                with self.assertRaisesRegex(ValueError, "^Source-navigation metadata failed display screening$"):
                    create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                 fixture.approval["analysisRunId"], include_source_files=True,
                                 approved_source_paths=[row["path"] for row in manifest["sourceFiles"]])
                with self.assertRaisesRegex(ValueError, "^Source-navigation metadata failed display screening$"):
                    approve_source_display(fixture.index, fixture.source_root, [fixture.call_site[0]])

                data = canonical(fixture.index)
                unavailable = "SOURCE_LABEL_DISPLAY_UNAVAILABLE"
                self.assert_refusal(self.invoke(data, fixture.approval, fixture.entry, withhold=(statement.encode(),)),
                                    "UNKNOWN", unavailable)
                self.assertEqual(self.lookup_target(fixture.index, fixture, fixture.approval,
                                                    require_display_approval=True),
                                 {"status": "UNKNOWN", "reason": unavailable})
                unequal = dict(fixture.approval, buildIdentity=dict(fixture.approval["buildIdentity"],
                                                                   **{field: label + " renamed"}))
                entry = dict(fixture.entry, module=unequal["buildIdentity"]["module"])
                self.assert_refusal(self.invoke(data, unequal, entry, withhold=(statement.encode(),)),
                                    "MISMATCH", "BUILD_IDENTITY_MISMATCH")

    def test_produced_statements_with_inline_comments_cannot_be_displayed_as_provenance(self):
        self.java.deadline = monotonic() + 60
        for layout, field, label, statement in (
            ("flat", "build", "return queuedUnits", "return queuedUnits; // forward the queued value"),
            ("nested", "module", ":rates:return queuedUnits", "return /* forward it */ queuedUnits; }"),
        ):
            with self.subTest(layout=layout, field=field):
                members = ["    static int reserved(int queuedUnits) {",
                           '        String delimiter = "/*";', f"        {statement}"]
                if layout == "flat":
                    members.append("    }")
                members.append('    static String closingDelimiter() { return "*/"; }')
                fixture = publish(self.java, layout, extra_members=members, legacy_index=True,
                                  **{field + "_override": label})
                manifest_path = fixture.artifact.with_name("manifest.json")
                manifest = json.loads(manifest_path.read_bytes())
                self.assertEqual(fixture.analysis["metadata"][field], label)
                self.assertEqual(fixture.analysis["input"]["artifactSha256"], file_digest(fixture.artifact))
                self.assertEqual(fixture.analysis["input"]["metadataInputSha256"], file_digest(manifest_path))
                self.assertEqual(fixture.index["indexSha256"], fixture.approval["indexSha256"])
                paths = [row["path"] for row in manifest["sourceFiles"]]
                screening_failure = "^Source-navigation metadata failed display screening$"
                with self.subTest(operation="public index"):
                    with self.assertRaisesRegex(ValueError, screening_failure):
                        create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                     fixture.approval["analysisRunId"], approved_source_paths=paths)
                approval = dict(fixture.approval)
                with self.subTest(operation="separate approval"):
                    with self.assertRaisesRegex(ValueError, screening_failure):
                        approval["sourceDisplay"] = approve_source_display(fixture.index, fixture.source_root, paths)
                self.assert_refusal(self.invoke(canonical(fixture.index), approval, fixture.entry,
                                                bytecode="launcher", withhold=(b"return queuedUnits",)),
                                    "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")

    def test_produced_statements_nested_in_control_flow_cannot_be_displayed_as_provenance(self):
        self.java.deadline = monotonic() + 60
        cases = (
            ("flat", "build", "syntheticAuditMarker++", "syntheticAuditMarker++",
             ("    static void reserve(int mode) {", "        int syntheticAuditMarker = 0;",
              "        if (mode > 0) syntheticAuditMarker++;", "    }")),
            ("nested", "module", ":prices:syntheticArchiveCount--", "syntheticArchiveCount--",
             ("    static void reserve(int mode) {", "        int syntheticArchiveCount = 0;",
              "        switch (mode) { case 0 -> /* 🧭 */ syntheticArchiveCount--; default -> {} }", "    }")),
            ("nested", "build", "reservedUnits++", "reservedUnits++",
             ("    record Quota(int units) {", "        Quota {", "            int reservedUnits = 0;",
              "            if (units > 0) reservedUnits++;", "        }", "    }")),
        )
        for layout, field, label, statement, members in cases:
            with self.subTest(layout=layout, field=field):
                fixture = publish(self.java, layout, extra_members=members, legacy_index=True,
                                  **{field + "_override": label})
                manifest_path = fixture.artifact.with_name("manifest.json")
                manifest = json.loads(manifest_path.read_bytes())
                paths = [row["path"] for row in manifest["sourceFiles"]]
                self.assertEqual(fixture.analysis["metadata"][field], label)
                self.assertEqual(fixture.analysis["input"]["metadataInputSha256"], file_digest(manifest_path))
                self.assertEqual(fixture.index["input"]["artifactSha256"], file_digest(fixture.artifact))
                source_lines = (fixture.source_root / fixture.call_site[0]).read_text(encoding="utf-8").splitlines()
                self.assertTrue(all(line in source_lines for line in members))

                screening_failure = "^Source-navigation metadata failed display screening$"
                with self.assertRaisesRegex(ValueError, screening_failure):
                    create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                 fixture.approval["analysisRunId"], approved_source_paths=paths)
                with self.assertRaisesRegex(ValueError, screening_failure):
                    approve_source_display(fixture.index, fixture.source_root, paths)
                self.assert_refusal(self.invoke(canonical(fixture.index), fixture.approval, fixture.entry,
                                                withhold=(statement.encode(),)),
                                    "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")

    def test_produced_package_and_import_declarations_cannot_be_displayed_as_provenance(self):
        self.java.deadline = monotonic() + 60
        cases = (
            ("flat", "package sample . signal", ("package", "    sample . signal;")),
            ("nested", "import pricing.book.store.Prices",
             ("package pricing.book.dispatch;", "import /* 🧭 overloads */ pricing.book.store.Prices;")),
        )
        for layout, label, header in cases:
            with self.subTest(layout=layout):
                fixture = publish(self.java, layout, caller_header=header, build_override=label, legacy_index=True)
                manifest_path = fixture.artifact.with_name("manifest.json")
                manifest = json.loads(manifest_path.read_bytes())
                paths = [row["path"] for row in manifest["sourceFiles"]]
                source = (fixture.source_root / fixture.call_site[0]).read_text(encoding="utf-8").splitlines()
                self.assertEqual(tuple(source[:len(header)]), header)
                self.assertTrue(all(label not in line for line in source))
                self.assertEqual(fixture.analysis["metadata"]["build"], label)
                self.assertEqual(fixture.analysis["input"]["metadataInputSha256"], file_digest(manifest_path))
                self.assertEqual(fixture.analysis["input"]["artifactSha256"], file_digest(fixture.artifact))
                self.assertEqual(fixture.index["input"]["sourceTreeSha256"], fixture.analysis["input"]["sourceTreeSha256"])
                self.assertEqual(fixture.index["buildIdentity"], fixture.approval["buildIdentity"])
                self.assertEqual(fixture.index["indexSha256"], fixture.approval["indexSha256"])

                screening_failure = "^Source-navigation metadata failed display screening$"
                index, approval = fixture.index, dict(fixture.approval)
                with self.subTest(operation="public index"):
                    with self.assertRaisesRegex(ValueError, screening_failure):
                        index = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                             approval["analysisRunId"], approved_source_paths=paths)
                        approval["indexSha256"] = index["indexSha256"]
                with self.subTest(operation="public index CLI"):
                    self.assert_refusal(self.invoke(canonical(index), approval, fixture.entry,
                                                    bytecode="launcher", withhold=(label.encode(),)),
                                        "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")
                approval = dict(fixture.approval)
                with self.subTest(operation="separate approval"):
                    with self.assertRaisesRegex(ValueError, screening_failure):
                        approval["sourceDisplay"] = approve_source_display(fixture.index, fixture.source_root, paths)
                with self.subTest(operation="separate approval CLI"):
                    self.assert_refusal(self.invoke(canonical(fixture.index), approval, fixture.entry,
                                                    bytecode="launcher", withhold=(label.encode(),)),
                                        "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")

    def test_compact_record_constructor_keeps_unrelated_calls_publishable(self):
        self.java.deadline = monotonic() + 60
        fixture = publish(self.java, "flat", legacy_index=True, extra_members=(
            "    record Envelope(@Deprecated int quantity, String... tags) {",
            "        Envelope {",
            "            if (quantity < 0) quantity = 0;",
            "        }",
            "    }",
        ))
        manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
        paths = [row["path"] for row in manifest["sourceFiles"]]
        self.assertRegex(fixture.analysis["provenance"]["javaVersion"], r"^21(?:[.+-]|$)")
        self.assertEqual(fixture.approval["buildIdentity"]["artifactSha256"], file_digest(fixture.artifact))
        args = (fixture.analysis, manifest, fixture.artifact, fixture.source_root, fixture.approval["analysisRunId"])

        with self.subTest(approval="in index"):
            screened = create_index(*args, approved_source_paths=paths, include_source_files=True)
            pins = dict(fixture.approval, indexSha256=screened["indexSha256"])
            self.assert_direct_call(fixture, screened, pins)
        with self.subTest(approval="separate"):
            display = approve_source_display(fixture.index, fixture.source_root, paths)
            pins = dict(fixture.approval, sourceDisplay=display)
            self.assertEqual(display["indexSha256"], pins["indexSha256"])
            self.assert_direct_call(fixture, fixture.index, pins)

    def test_enum_initializers_keep_unrelated_calls_publishable(self):
        cases = (
            ("flat", "INACTIVE", ("    enum State { ACTIVE, INACTIVE }",)),
            ("nested", "4 + 5", (
                "    enum Lane {",
                "        OPEN, @Deprecated CLOSED(/* no arguments */), RESERVED(4 + 5),",
                "        MAINTENANCE { int seats() { return 0; } };",
                "        Lane() {}",
                "        Lane(int slots) {}",
                "    }",
            )),
        )
        for layout, directory, members in cases:
            with self.subTest(layout=layout):
                self.java.deadline = monotonic() + 60
                fixture = publish(self.java, layout, legacy_index=True, extra_members=members,
                                  package_info_directory=directory)
                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                paths = {row["path"] for row in manifest["sourceFiles"]}
                withheld = f"{directory}/package-info.java"
                self.assertIn(withheld, paths)
                private_markers = (withheld.encode(), str(fixture.source_root).encode())
                self.assertRegex(fixture.analysis["provenance"]["javaVersion"], r"^21(?:[.+-]|$)")
                self.assertEqual(fixture.approval["buildIdentity"]["artifactSha256"], file_digest(fixture.artifact))
                other_artifact = self.fixtures[layout][0].approval["buildIdentity"]
                self.assertEqual(fixture.approval["buildIdentity"]["build"], other_artifact["build"])
                self.assertNotEqual(fixture.approval["buildIdentity"]["artifactSha256"], other_artifact["artifactSha256"])

                with self.subTest(approval="in index"):
                    screened = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                            fixture.approval["analysisRunId"], approved_source_paths=paths)
                    self.assertEqual(set(screened["input"]["displaySourcePaths"]), paths - {withheld})
                    approved_digest = sha(canonical({key: value for key, value in screened.items()
                                                     if key != "indexSha256"}))
                    self.assertEqual(screened["indexSha256"], approved_digest)
                    pins = dict(fixture.approval, indexSha256=approved_digest)
                    self.assert_direct_call(fixture, screened, pins, withhold=private_markers)
                    self.assert_refusal(self.invoke(canonical(screened), dict(pins, buildIdentity=other_artifact),
                                                    fixture.entry, bytecode="launcher"),
                                        "MISMATCH", "BUILD_IDENTITY_MISMATCH")
                with self.subTest(approval="separate"):
                    display = approve_source_display(fixture.index, fixture.source_root, paths)
                    self.assertEqual(set(display["paths"]), paths - {withheld})
                    self.assertEqual(display["indexSha256"], fixture.approval["indexSha256"])
                    pins = dict(fixture.approval, sourceDisplay=display)
                    self.assert_direct_call(fixture, fixture.index, pins, bytecode="environment",
                                            withhold=private_markers)
                    self.assert_refusal(self.invoke(canonical(fixture.index), dict(pins, buildIdentity=other_artifact),
                                                    fixture.entry), "MISMATCH", "BUILD_IDENTITY_MISMATCH")

                self.assert_refusal(self.invoke(canonical(fixture.index), fixture.approval, fixture.entry,
                                                withhold=private_markers),
                                    "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")

    def assert_direct_call(self, fixture, index, pins, *, bytecode="launcher", withhold=()):
        code, result = self.invoke(canonical(index), pins, fixture.entry, bytecode=bytecode, withhold=withhold)
        self.assertEqual(code, 0, result)
        self.assertEqual((result["status"], result["observation"], result["reasons"]),
                         ("FOUND", "NOT_COLLECTED", []))
        self.assertEqual(result["entry"], fixture.entry)
        self.assertEqual(result["provenance"], {
            **fixture.approval, "indexSha256": index["indexSha256"], "analyzer": "javaparser",
            "analyzerVersion": self.versions["javaparser"],
            "adapterVersion": fixture.analysis["provenance"]["adapterVersion"],
            "configSha256": index["configSha256"], "sourceTreeSha256": fixture.analysis["input"]["sourceTreeSha256"],
        })
        (call,) = result["calls"]
        self.assertEqual((call["target"], call["kind"]), (fixture.target, "declared-call"))
        self.assert_location(call["callSite"], fixture.call_site, "call-site")
        self.assert_location(call["declaration"], fixture.target_location, "declaration")
        self.assertNotEqual(call["callSite"]["line"], call["declaration"]["line"])

    def test_original_source_manifest_with_extra_metadata_preserves_locations(self):
        fixture = self.fixtures["nested"][0]
        manifest = fixture.artifact.with_name("manifest.json")
        files = json.loads(manifest.read_bytes())["sourceFiles"]
        self.assertEqual(files[0]["language"], "java")
        self.assertEqual(fixture.index["input"]["metadataInputSha256"], file_digest(manifest))
        self.assertEqual(fixture.index["input"]["sourceFiles"], [
            {"path": path, "sha256": file_digest(fixture.source_root / path)}
            for path in sorted(row["path"] for row in files)
        ])
        approval = fixture.approval
        code, result = self.invoke(canonical(fixture.index), approval, fixture.entry, withhold=(b'"language"',))
        self.assertEqual((code, result["status"], result["reasons"]), (0, "FOUND", []))
        self.assertEqual(result["provenance"]["sourceTreeSha256"], fixture.index["input"]["sourceTreeSha256"])
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
        (call,) = result["calls"]
        self.assertEqual(call["target"], fixture.target)
        self.assert_location(call["callSite"], fixture.call_site, "call-site")
        self.assert_location(call["declaration"], fixture.target_location, "declaration")

    def test_producer_uses_files_and_keeps_caller_inputs_intact(self):
        fixture = self.fixtures["nested"][0]
        manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
        manifest["sourceFiles"].reverse()
        for row in manifest["sourceFiles"]:
            row["localPath"] = str(fixture.source_root / row["path"])
            row["body"] = "private manifest content"
        analysis = deepcopy(fixture.analysis)
        analysis["input"]["sourceFiles"] = [{"path": str(fixture.artifact), "sha256": "0" * 64}]
        analysis["input"]["displaySourcePaths"] = ["unconfirmed/Other.java"]
        inputs_before = deepcopy((analysis, manifest))

        index = create_index(analysis, manifest, fixture.artifact, fixture.source_root,
                             fixture.approval["analysisRunId"], include_source_files=True,
                             approved_source_paths=fixture.index["input"]["displaySourcePaths"])
        self.assertEqual((analysis, manifest), inputs_before)
        self.assertIsNot(index["input"], analysis["input"])
        self.assertEqual(index, fixture.index)
        code, result = self.invoke(canonical(index), fixture.approval, fixture.entry,
                                   withhold=(os.fsencode(fixture.source_root), b"private manifest content"))
        self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                         (0, "FOUND", fixture.approval["indexSha256"]))
        (call,) = result["calls"]
        self.assert_location(call["callSite"], fixture.call_site, "call-site")
        self.assert_location(call["declaration"], fixture.target_location, "declaration")

    def lookup_target(self, index, fixture, approval, *, require_source_paths=False, require_display_approval=False,
                      approved_source_display=None):
        return lookup_declaration_from_source(
            index, tuple(fixture.target[field] for field in KEY_FIELDS),
            approved_build_identity=approval["buildIdentity"],
            approved_analysis_run_id=approval["analysisRunId"],
            approved_index_sha256=approval["indexSha256"],
            require_source_paths=require_source_paths,
            require_display_approval=require_display_approval,
            approved_source_display=approved_source_display,
        )

    def test_declaration_lookup_preserves_a_produced_decomposed_path_with_spaces(self):
        fixture = self.fixtures["flat"][0]
        location = self.lookup_target(fixture.index, fixture, fixture.approval, require_source_paths=True)
        self.assertEqual((location["status"], location.get("source"), location.get("line")),
                         ("MATCHED", *fixture.target_location))
        for field in ("analysisRunId", "indexSha256"):
            self.assertEqual(location[field], fixture.approval[field])
        self.assertEqual(location["configSha256"], fixture.index["configSha256"])

    def test_actual_source_moves_preserve_locations_when_the_manifest_matches(self):
        self.assertEqual(self.moved["flat"].call_site[0], "generated/new-layout/Relay.java")
        for layout, fixture in self.moved.items():
            with self.subTest(layout=layout):
                original = self.fixtures[layout][0]
                self.assertNotEqual(fixture.call_site[0], original.call_site[0])
                self.assertNotEqual(fixture.index["input"]["sourceTreeSha256"],
                                    original.index["input"]["sourceTreeSha256"])
                code, result = self.invoke(canonical(fixture.index), fixture.approval, fixture.entry)
                self.assertEqual((code, result["status"], result["reasons"], result["observation"]),
                                 (0, "FOUND", [], "NOT_COLLECTED"))
                (call,) = result["calls"]
                self.assertEqual(call["target"], original.target)
                self.assert_location(call["callSite"], fixture.call_site, "call-site")
                self.assert_location(call["declaration"], fixture.target_location, "declaration")
                self.assertNotEqual(call["callSite"]["line"], call["declaration"]["line"])
                self.assertEqual(result["provenance"]["sourceTreeSha256"], fixture.index["input"]["sourceTreeSha256"])
                for field, value in self.identity_pins(fixture).items():
                    self.assertEqual(result["provenance"][field], value)
                index = deepcopy(fixture.index)
                index["input"]["sourceFiles"] = original.index["input"]["sourceFiles"]
                data, approval = self.repin(index, fixture)
                self.assert_locations_withheld(data, approval, fixture)

    def test_produced_unsafe_paths_withhold_only_affected_locations(self):
        self.java.deadline = monotonic() + 45
        for layout, paths, marker, verbatim in (
            ("flat", {"caller_filename": "return tail().java"}, b"return tail()", False),
            ("nested", {"caller_directory": "generated (/private/syntheticLocation)/runtime"},
             b"/private/syntheticLocation", False),
            ("flat", {"moved": True, "caller_directory": "syntheticReviewCounter++",
                      "extra_members": ("    static void count() {", "        int syntheticReviewCounter = 0;",
                                        "        syntheticReviewCounter++", "        ;", "    }")},
             b"syntheticReviewCounter++", True),
            ("nested", {"moved": True, "caller_directory": "output/return-localOffset",
                        "extra_members": ("    static int offset(int localOffset) {",
                                          "        return-localOffset", "        ;", "    }")},
             b"return-localOffset", True),
        ):
            with self.subTest(layout=layout, marker=marker):
                fixture = publish(self.java, layout, include_source_files=False, **paths)
                index, approval = fixture.index, fixture.approval
                source, line = fixture.call_site
                self.assertIn(marker, os.fsencode(source))
                if verbatim:
                    source_lines = (fixture.source_root / source).read_bytes().splitlines()
                    self.assertIn(marker, [line.strip() for line in source_lines])
                source_manifest = {row["path"]: row["sha256"] for row in fixture.analysis["metadata"]["sourceFiles"]}
                self.assertEqual(source_manifest[source], file_digest(fixture.source_root / source))
                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                with self.assertRaisesRegex(ValueError, "^Source file inventory requires display approval for every path$"):
                    create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                 approval["analysisRunId"], include_source_files=True,
                                 approved_source_paths=list(source_manifest))
                parser = fixture.analysis["tools"]["javaparser"]
                (record,) = (row for row in parser["calls"] if row["caller"] == fixture.entry)
                self.assertEqual((record["source"], record["line"], record["target"]), (source, line, fixture.target))
                published = canonical(index)
                self.assertNotIn(marker, published)
                self.assertNotIn("sourceFiles", index["input"])
                (published_call,) = (row for row in index["staticEvidence"]["javaparser"]["calls"]
                                     if row["caller"] == fixture.entry)
                self.assertFalse({"source", "line"} & published_call.keys())
                code, result = self.invoke(published, approval, fixture.entry, withhold=(marker,))
                self.assertEqual((code, result["status"], result["observation"]), (0, "PARTIAL", "NOT_COLLECTED"))
                for field, value in approval.items():
                    self.assertEqual(result["provenance"][field], value)
                self.assertEqual(result["provenance"]["sourceTreeSha256"], index["input"]["sourceTreeSha256"])
                declaration = {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"}
                self.assertEqual(result["entryDeclaration"], declaration)
                (call,) = result["calls"]
                self.assertEqual(call["target"], fixture.target)
                self.assertEqual(call["callSite"], {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})
                reasons = {"ENTRY_DECLARATION_UNAVAILABLE", "CALL_SITE_LOCATION_UNAVAILABLE"}
                if source == fixture.target_location[0]:
                    self.assertIn(marker, (fixture.source_root / source).read_bytes())
                    self.assertEqual(call["declaration"], declaration)
                    reasons.add("TARGET_DECLARATION_UNAVAILABLE")
                else:
                    self.assert_location(call["declaration"], fixture.target_location, "declaration")
                self.assertEqual(result["reasons"], sorted(reasons))

                # A v1 index with an unscreened approval must also withhold locations.
                raw_input = dict(fixture.analysis["input"], displaySourcePaths=sorted(source_manifest))
                raw_rows = dict(index, input=raw_input, staticEvidence=fixture.analysis["tools"])
                data, pins = self.repin(raw_rows, fixture)
                code, result = self.invoke(data, pins, fixture.entry, withhold=(marker,))
                self.assertEqual((code, result["status"], result["reasons"]),
                                 (0, "PARTIAL", ["CALL_SITE_LOCATION_UNAVAILABLE", "ENTRY_DECLARATION_UNAVAILABLE",
                                                 "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE",
                                                 "TARGET_DECLARATION_UNAVAILABLE"]))
                self.assertEqual(result["provenance"]["indexSha256"], pins["indexSha256"])
                self.assertEqual(result["entryDeclaration"], {
                    "status": "PARTIAL", "reason": "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE",
                })
                (call,) = result["calls"]
                self.assertEqual(call["target"], fixture.target)
                self.assertEqual(call["callSite"], {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})
                self.assertEqual(call["declaration"], result["entryDeclaration"])

    def test_produced_paths_matching_nested_expressions_withhold_locations(self):
        self.java.deadline = monotonic() + 60
        for layout, path_options, expression, statement, probe in (
            ("flat", {"caller_directory": "rateProbe(95731)"}, "rateProbe(95731)",
             "return rateProbe(95731);", "rateProbe"),
            ("nested", {"caller_filename": "stockProbe( 84219).java"}, "stockProbe( 84219)",
             "return 1 + stockProbe(/* synthetic */84219);", "stockProbe"),
        ):
            with self.subTest(layout=layout):
                members = ("    static int reserve() {", f"        {statement}", "    }",
                           f"    static int {probe}(int number) {{ return number; }}")
                fixture = publish(self.java, layout, extra_members=members, legacy_index=True, **path_options)
                source, line = fixture.call_site
                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                paths = {row["path"]: row["sha256"] for row in manifest["sourceFiles"]}
                marker = expression.encode()
                self.assertIn(expression, source)
                self.assertEqual(paths[source], file_digest(fixture.source_root / source))
                self.assertIn(members[1], (fixture.source_root / source).read_text().splitlines())
                parser = fixture.analysis["tools"]["javaparser"]
                (raw_call,) = (row for row in parser["calls"] if row["caller"] == fixture.entry)
                self.assertEqual((raw_call["source"], raw_call["line"], raw_call["target"]),
                                 (source, line, fixture.target))
                self.assertTrue(any(row["caller"]["name"] == "reserve" and row["target"]["name"] == probe
                                    for row in parser["calls"]))
                self.assertEqual(fixture.analysis["input"]["artifactSha256"], file_digest(fixture.artifact))

                published = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                         fixture.approval["analysisRunId"], approved_source_paths=list(paths))
                display = approve_source_display(fixture.index, fixture.source_root, list(paths))
                for index, pins in (
                    (published, dict(fixture.approval, indexSha256=published["indexSha256"])),
                    (fixture.index, dict(fixture.approval, sourceDisplay=display)),
                ):
                    with self.subTest(published=index is published):
                        code, result = self.invoke(canonical(index), pins, fixture.entry, bytecode="launcher",
                                                   withhold=(marker,))
                        self.assertEqual((code, result["status"], result["entry"], result["observation"]),
                                         (0, "PARTIAL", fixture.entry, "NOT_COLLECTED"))
                        for field in fixture.approval:
                            self.assertEqual(result["provenance"][field], pins[field])
                        self.assertEqual(result["provenance"]["sourceTreeSha256"],
                                         fixture.analysis["input"]["sourceTreeSha256"])
                        (call,) = result["calls"]
                        self.assertEqual(call["target"], fixture.target)
                        missing_site = {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"}
                        self.assertEqual(call["callSite"], missing_site)
                        self.assertEqual(result["entryDeclaration"], {
                            "status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION" if index is published
                            else "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE",
                        })
                        reasons = ["CALL_SITE_LOCATION_UNAVAILABLE", "ENTRY_DECLARATION_UNAVAILABLE"]
                        if source == fixture.target_location[0]:
                            self.assertEqual(call["declaration"], result["entryDeclaration"])
                            reasons.append("TARGET_DECLARATION_UNAVAILABLE")
                        else:
                            self.assert_location(call["declaration"], fixture.target_location, "declaration")
                        self.assertEqual(result["reasons"], reasons)
                self.assertNotIn(marker, canonical(published))
                self.assertNotIn(source, display["paths"])

    def test_produced_relative_path_with_embedded_local_root_is_withheld(self):
        self.java.deadline = monotonic() + 45
        root = self.java.directory.as_posix()
        fixture = publish(self.java, "nested", caller_directory=f"generated {root}/derived", legacy_index=True)
        source, line = fixture.call_site
        self.assertTrue(self.java.directory.is_absolute())
        self.assertIn(root, source)
        manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
        paths = {row["path"]: row["sha256"] for row in manifest["sourceFiles"]}
        self.assertEqual(paths[source], file_digest(fixture.source_root / source))
        (raw_call,) = (row for row in fixture.analysis["tools"]["javaparser"]["calls"] if row["caller"] == fixture.entry)
        self.assertEqual((raw_call["source"], raw_call["line"]), (source, line))

        published = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                 fixture.approval["analysisRunId"], approved_source_paths=list(paths))
        display = approve_source_display(fixture.index, fixture.source_root, list(paths))
        for index, pins in (
            (published, dict(fixture.approval, indexSha256=published["indexSha256"])),
            (fixture.index, dict(fixture.approval, sourceDisplay=display)),
        ):
            with self.subTest(published=index is published):
                code, result = self.invoke(canonical(index), pins, fixture.entry, bytecode="launcher",
                                           withhold=(root.encode(),))
                self.assertEqual((code, result["status"], result["observation"]), (0, "PARTIAL", "NOT_COLLECTED"))
                self.assertEqual(result["reasons"], ["CALL_SITE_LOCATION_UNAVAILABLE", "ENTRY_DECLARATION_UNAVAILABLE"])
                self.assertEqual({field: result["provenance"][field] for field in fixture.approval},
                                 {field: pins[field] for field in fixture.approval})
                self.assertEqual(result["provenance"]["sourceTreeSha256"], fixture.index["input"]["sourceTreeSha256"])
                (call,) = result["calls"]
                self.assertEqual(call["target"], fixture.target)
                self.assertEqual(call["callSite"], {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})
                self.assert_location(call["declaration"], fixture.target_location, "declaration")
                self.assertNotIn("source", result["entryDeclaration"])
                self.assertNotIn("line", result["entryDeclaration"])
        self.assertNotIn(root.encode(), canonical(published))
        self.assertNotIn(root.encode(), canonical(display))
        unsafe_display = dict(display, paths=sorted(paths))
        code, result = self.invoke(canonical(fixture.index), dict(fixture.approval, sourceDisplay=unsafe_display),
                                   fixture.entry, withhold=(root.encode(),))
        self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                         (0, "PARTIAL", fixture.approval["indexSha256"]))
        self.assertIn("SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE", result["reasons"])
        self.assertEqual(result["calls"][0]["callSite"],
                         {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})

    def test_withholding_an_unrelated_file_preserves_confirmed_empty(self):
        for layout, (fixture, _) in self.fixtures.items():
            parser = fixture.analysis["tools"]["javaparser"]
            manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
            all_paths = {row["path"] for row in manifest["sourceFiles"]}
            self.assertEqual(set(fixture.index["input"]["displaySourcePaths"]), all_paths)
            # The caller's file contains both calls and unresolved/excluded diagnostics.
            # The separate nested class file contains a call and its own empty method.
            for selected, unrelated in ((fixture.nested_empty, fixture.entry), (fixture.empty, fixture.nested_caller)):
                with self.subTest(layout=layout, selected=selected):
                    (call,) = (row for row in parser["calls"] if row["caller"] == unrelated)
                    (declaration,) = (row for row in parser["methods"]
                                      if all(row[key] == value for key, value in selected.items()))
                    hidden = call["source"]
                    self.assertNotEqual(hidden, declaration["source"])
                    results = []
                    for paths in (all_paths, all_paths - {hidden}):
                        if paths == all_paths:
                            index, pins = self.publish_without_inventory(fixture)
                            data = canonical(index)
                        else:
                            index = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                                 fixture.approval["analysisRunId"], approved_source_paths=paths)
                            data, pins = self.repin(index, fixture)
                        withhold = () if hidden in paths else (json.dumps(hidden)[1:-1].encode(),)
                        code, result = self.invoke(data, pins, selected, withhold=withhold)
                        self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                                         (0, "EMPTY", [], []))
                        self.assert_location(result["entryDeclaration"], (declaration["source"], declaration["line"]),
                                             "declaration")
                        self.assertEqual(result["provenance"]["indexSha256"], pins["indexSha256"])
                        results.append(result)
                        if hidden not in paths:
                            self.assertNotIn(os.fsencode(hidden), data)
                            rows = index["staticEvidence"]["javaparser"]["calls"]
                            (hidden_call,) = (row for row in rows if row["caller"] == unrelated)
                            self.assertFalse({"source", "line"} & hidden_call.keys())
                            del hidden_call["sourceGroup"]
                            incomplete_data, incomplete_pins = self.repin(index, fixture)
                            code, incomplete = self.invoke(incomplete_data, incomplete_pins, selected, withhold=withhold)
                            self.assertEqual((code, incomplete["status"], incomplete["reasons"], incomplete["calls"]),
                                             (0, "PARTIAL", ["CALL_SITE_LOCATION_UNAVAILABLE"], []))
                            self.assertEqual(incomplete["provenance"]["indexSha256"], incomplete_pins["indexSha256"])
                    self.assertNotEqual(results[0]["provenance"]["indexSha256"],
                                        results[1]["provenance"]["indexSha256"])
                    self.assertEqual(results[0]["provenance"]["sourceTreeSha256"],
                                     results[1]["provenance"]["sourceTreeSha256"])

    def test_display_approval_is_required_for_cli_and_bound_by_the_index_pin(self):
        fixture = self.fixtures["flat"][0]
        manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
        legacy = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                              fixture.approval["analysisRunId"])
        self.assertNotIn("displaySourcePaths", legacy["input"])
        self.assertIn(os.fsencode(fixture.call_site[0]), canonical(legacy))
        data, approval = self.repin(legacy, fixture)
        self.assert_refusal(self.invoke(data, approval, fixture.entry), "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")
        unavailable = {"status": "PARTIAL", "reason": "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE"}
        for field in ("displaySourcePaths", "sourcePathPolicy"):
            index = deepcopy(fixture.index)
            # A verified file inventory alone cannot give permission to display a path.
            del index["input"][field]
            data, approval = self.repin(index, fixture)
            self.assert_refusal(self.invoke(data, fixture.approval, fixture.entry),
                                "MISMATCH", "INDEX_DIGEST_MISMATCH")
            self.assertEqual(self.lookup_target(index, fixture, approval, require_display_approval=True), unavailable)
            code, result = self.invoke(data, approval, fixture.entry, withhold=(os.fsencode(fixture.call_site[0]),))
            self.assertEqual((code, result["status"], result["observation"]), (0, "PARTIAL", "NOT_COLLECTED"))
            self.assertEqual({field: result["provenance"][field] for field in approval}, approval)
            self.assertEqual(result["provenance"]["sourceTreeSha256"], legacy["input"]["sourceTreeSha256"])
            self.assertIn(unavailable["reason"], result["reasons"])
            self.assertEqual(result["entryDeclaration"], unavailable)
            (call,) = result["calls"]
            self.assertEqual(call["target"], fixture.target)
            self.assertEqual(call["declaration"], unavailable)
            self.assertEqual(call["callSite"], {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})

        index = deepcopy(fixture.index)
        index["input"]["displaySourcePaths"] = {"path": fixture.call_site[0]}
        data, approval = self.repin(index, fixture)
        self.assert_refusal(self.invoke(data, approval, fixture.entry),
                            "UNSUPPORTED", "INVALID_SOURCE_PATH_DISPLAY_APPROVAL")

    def test_unavailable_statement_ranges_and_stale_approval_do_not_expose_the_graph(self):
        fixture = self.fixtures["nested"][0]
        manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
        paths = [row["path"] for row in manifest["sourceFiles"]]
        args = (fixture.analysis, manifest, fixture.artifact, fixture.source_root, fixture.approval["analysisRunId"])
        legacy = create_index(*args)
        legacy_pins = dict(fixture.approval, indexSha256=legacy["indexSha256"])
        display = approve_source_display(legacy, fixture.source_root, paths)
        with patch.dict(os.environ, {"JDK21_HOME": str(self.java.directory / "missing-jdk")}):
            with self.assertRaisesRegex(ValueError, "^Java source ranges unavailable for display screening$"):
                create_index(*args, approved_source_paths=paths)
            with self.assertRaisesRegex(ValueError, "^Java source ranges unavailable for display screening$"):
                approve_source_display(legacy, fixture.source_root, paths)
            self.assert_refusal(self.invoke(canonical(legacy), legacy_pins, fixture.entry),
                                "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")
            code, result = self.invoke(canonical(legacy), dict(legacy_pins, sourceDisplay=display), fixture.entry)
            self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                             (0, "FOUND", legacy_pins["indexSha256"]))

        for previous_policy in ("verified-source-labels-v1", "verified-source-labels-v2"):
            with self.subTest(previous_policy=previous_policy):
                stale = dict(legacy_pins, sourceDisplay=dict(display, policy=previous_policy))
                self.assert_refusal(self.invoke(canonical(legacy), stale, fixture.entry, bytecode="launcher"),
                                    "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")
                index = deepcopy(fixture.index)
                index["input"]["sourcePathPolicy"] = index["sourceDisplay"]["policy"] = previous_policy
                data, pins = self.repin(index, fixture)
                self.assert_refusal(self.invoke(data, pins, fixture.entry, bytecode="launcher"),
                                    "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")
                self.assertEqual(self.lookup_target(index, fixture, pins, require_display_approval=True),
                                 {"status": "UNKNOWN", "reason": "SOURCE_LABEL_DISPLAY_UNAVAILABLE"})

    def test_present_unsupported_display_policy_withholds_the_entire_graph(self):
        for layout, (fixture, _) in self.fixtures.items():
            for policy, reason in (
                ([], "INVALID_SOURCE_PATH_POLICY"),
                (None, "INVALID_SOURCE_PATH_POLICY"),
                ("verified-source-labels-v4", "UNSUPPORTED_SOURCE_PATH_POLICY"),
            ):
                for container, field in (("input", "sourcePathPolicy"), ("sourceDisplay", "policy")):
                    with self.subTest(layout=layout, policy=policy, container=container):
                        index = deepcopy(fixture.index)
                        index[container][field] = policy
                        data, approval = self.repin(index, fixture)
                        expected = {"status": "UNSUPPORTED", "reason": reason}
                        self.assertEqual(self.lookup_target(index, fixture, approval), expected)
                        self.assertEqual(self.lookup_target(index, fixture, approval, require_display_approval=True),
                                         expected)
                        self.assert_refusal(self.invoke(data, approval, fixture.entry, bytecode="launcher"),
                                            "UNSUPPORTED", reason)

    def test_separate_approval_can_only_narrow_screened_publication(self):
        for layout, (fixture, _) in self.fixtures.items():
            with self.subTest(layout=layout):
                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                legacy = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                      fixture.approval["analysisRunId"])
                self.assertEqual(legacy["input"], fixture.analysis["input"])
                self.assertEqual(legacy["staticEvidence"], fixture.analysis["tools"])
                self.assertNotIn("displaySourcePaths", legacy["input"])
                self.assertNotIn("sourceFiles", legacy["input"])
                legacy_data = canonical(legacy)
                digest = sha(canonical({key: value for key, value in legacy.items() if key != "indexSha256"}))
                self.assertEqual(legacy["indexSha256"], digest)
                pins = dict(fixture.approval, indexSha256=digest)
                allowed_paths = sorted({fixture.call_site[0], fixture.target_location[0]})
                display = approve_source_display(legacy, fixture.source_root, allowed_paths)
                approval = dict(pins, sourceDisplay=display)
                self.assertEqual(display["indexSha256"], pins["indexSha256"])
                self.assertEqual(display["paths"], allowed_paths)
                self.assert_refusal(self.invoke(legacy_data, dict(pins, displaySourcePaths=allowed_paths),
                                                fixture.entry), "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")
                self.assert_refusal(self.invoke(legacy_data, dict(approval, sourceDisplay=dict(
                    display, indexSha256=fixture.approval["indexSha256"])), fixture.entry),
                    "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")
                for approved in (approval, dict(approval, displaySourcePaths=allowed_paths)):
                    code, result = self.invoke(legacy_data, approved, fixture.entry, bytecode="launcher")
                    self.assertEqual((code, result["status"], result["reasons"]), (0, "FOUND", []))
                    self.assertEqual({field: result["provenance"][field] for field in pins}, pins)
                    self.assertEqual(result["provenance"]["sourceTreeSha256"], legacy["input"]["sourceTreeSha256"])
                    (edge,) = result["calls"]
                    self.assertEqual(edge["target"], fixture.target)
                    self.assert_location(edge["callSite"], fixture.call_site, "call-site")
                    self.assert_location(edge["declaration"], fixture.target_location, "declaration")
                self.assert_refusal(self.invoke(legacy_data, dict(approval, indexSha256=fixture.approval["indexSha256"]),
                                                fixture.entry), "MISMATCH", "INDEX_DIGEST_MISMATCH")
                data = canonical(fixture.index)
                pins = self.identity_pins(fixture)
                approval = dict(pins, displaySourcePaths=allowed_paths)
                code, result = self.invoke(data, approval, fixture.entry, bytecode="launcher")
                self.assertEqual((code, result["status"]), (0, "FOUND"), result)
                self.assertEqual((result["reasons"], result["observation"]), ([], "NOT_COLLECTED"))
                self.assertEqual(result["provenance"], {
                    **pins, "analyzer": "javaparser", "analyzerVersion": self.versions["javaparser"],
                    "adapterVersion": legacy["config"]["adapter"], "configSha256": legacy["configSha256"],
                    "sourceTreeSha256": fixture.analysis["input"]["sourceTreeSha256"],
                })
                (edge,) = result["calls"]
                self.assertEqual(edge["target"], fixture.target)
                self.assert_location(edge["callSite"], fixture.call_site, "call-site")
                self.assert_location(edge["declaration"], fixture.target_location, "declaration")
                self.assertNotEqual(edge["callSite"]["line"], edge["declaration"]["line"])
                denied_path = fixture.target_location[0]
                restricted = dict(approval, displaySourcePaths=[path for path in allowed_paths if path != denied_path])
                code, result = self.invoke(data, restricted, fixture.entry, withhold=(json.dumps(denied_path).encode(),))
                self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                                 (0, "PARTIAL", pins["indexSha256"]))
                self.assertEqual(result["calls"][0]["declaration"], {
                    "status": "PARTIAL", "reason": "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE",
                })

                # An independent approval cannot broaden the publisher's explicit decision.
                published = deepcopy(fixture.index)
                published["input"]["displaySourcePaths"].remove(denied_path)
                published_data, published_pins = self.repin(published, fixture)
                code, result = self.invoke(published_data, dict(published_pins, displaySourcePaths=allowed_paths),
                                           fixture.entry, withhold=(json.dumps(denied_path).encode(),))
                self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                                 (0, "PARTIAL", published_pins["indexSha256"]))
                self.assertEqual(result["calls"][0]["declaration"], {
                    "status": "PARTIAL", "reason": "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE",
                })
                self.assert_refusal(self.invoke(data, dict(approval, displaySourcePaths=["/private/Other.java"]),
                                                fixture.entry, withhold=(b"/private/Other.java",)),
                                    "UNSUPPORTED", "INVALID_INDEX_APPROVAL")

    def test_digest_bound_display_approval_also_restricts_a_screened_publication(self):
        fixture = self.fixtures["nested"][0]
        site, target = fixture.call_site[0], fixture.target_location[0]
        self.assertNotEqual(site, target)
        self.assertTrue({site, target} <= set(fixture.index["sourceDisplay"]["paths"]))
        display = approve_source_display(fixture.index, fixture.source_root, [site])
        self.assertEqual(display["paths"], [site])
        self.assertEqual(display["indexSha256"], fixture.approval["indexSha256"])
        approval = dict(fixture.approval, sourceDisplay=display, displaySourcePaths=[site, target])
        code, result = self.invoke(canonical(fixture.index), approval, fixture.entry, bytecode="launcher",
                                   withhold=(json.dumps(target)[1:-1].encode(),))
        self.assertEqual((code, result["status"], result["observation"], result["reasons"]),
                         (0, "PARTIAL", "NOT_COLLECTED", ["TARGET_DECLARATION_UNAVAILABLE"]))
        self.assertEqual({field: result["provenance"][field] for field in fixture.approval}, fixture.approval)
        self.assertEqual(result["provenance"]["sourceTreeSha256"], fixture.analysis["input"]["sourceTreeSha256"])
        (edge,) = result["calls"]
        self.assertEqual(edge["target"], fixture.target)
        self.assert_location(edge["callSite"], fixture.call_site, "call-site")
        self.assertEqual(edge["declaration"], {"status": "PARTIAL", "reason": "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE"})
        self.assertEqual(self.lookup_target(fixture.index, fixture, fixture.approval, approved_source_display=display),
                         edge["declaration"])

        # Apply the embedded approval even without the duplicate publisher fields.
        embedded = deepcopy(fixture.index)
        embedded["sourceDisplay"] = {field: value for field, value in display.items() if field != "indexSha256"}
        del embedded["input"]["sourcePathPolicy"], embedded["input"]["displaySourcePaths"]
        data, embedded_pins = self.repin(embedded, fixture)
        code, embedded_result = self.invoke(data, embedded_pins, fixture.entry, bytecode="launcher",
                                            withhold=(json.dumps(target)[1:-1].encode(),))
        self.assertEqual((code, embedded_result["status"], embedded_result["provenance"]["indexSha256"]),
                         (0, "PARTIAL", embedded_pins["indexSha256"]))
        self.assertEqual(embedded_result["calls"], [edge])
        self.assertEqual(self.lookup_target(embedded, fixture, embedded_pins), edge["declaration"])

        manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
        narrower_publication = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                            fixture.approval["analysisRunId"], approved_source_paths=[site])
        wide_display = approve_source_display(narrower_publication, fixture.source_root, [site, target])
        self.assertEqual(wide_display["paths"], sorted([site, target]))
        narrow_pins = dict(fixture.approval, indexSha256=wide_display["indexSha256"])
        code, result = self.invoke(canonical(narrower_publication), dict(narrow_pins, sourceDisplay=wide_display),
                                   fixture.entry, bytecode="launcher", withhold=(json.dumps(target)[1:-1].encode(),))
        self.assertEqual((code, result["status"], result["reasons"]), (0, "PARTIAL", ["TARGET_DECLARATION_UNAVAILABLE"]))
        self.assertEqual({field: result["provenance"][field] for field in narrow_pins}, narrow_pins)
        self.assertEqual(result["calls"][0]["declaration"], {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"})

        for changed in (dict(display, indexSha256="0" * 64), dict(display, metadataSha256="0" * 64)):
            with self.subTest(changed=changed):
                self.assert_refusal(self.invoke(canonical(fixture.index), dict(approval, sourceDisplay=changed),
                                                fixture.entry, bytecode="launcher"),
                                    "UNKNOWN", "SOURCE_LABEL_DISPLAY_UNAVAILABLE")

    def test_requested_inventory_rejects_an_unapproved_file_unrelated_to_calls(self):
        self.java.deadline = monotonic() + 45
        for layout, directory in (("flat", "package labels;private"), ("nested", "metadata (local")):
            with self.subTest(layout=layout):
                fixture = publish(self.java, layout, package_info_directory=directory, include_source_files=False)
                index, approval = fixture.index, fixture.approval
                path = f"{directory}/package-info.java"
                manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
                self.assertIn({"path": path, "sha256": file_digest(fixture.source_root / path)},
                              manifest["sourceFiles"])
                package = fixture.analysis["scope"]["includePackage"].replace(".", "/")
                with ZipFile(fixture.artifact) as jar:
                    self.assertIn(f"{package}/metadata/package-info.class", jar.namelist())
                parser = fixture.analysis["tools"]["javaparser"]
                for field in ("methods", "calls", "unresolved", "excluded"):
                    self.assertFalse(any(row.get("source") == path for row in parser[field]))

                self.assertNotIn("sourceFiles", index["input"])
                code, result = self.invoke(canonical(index), approval, fixture.entry, withhold=(path.encode(),))
                self.assertEqual((code, result["status"], result["reasons"]), (0, "FOUND", []))
                self.assertEqual({field: result["provenance"][field] for field in approval}, approval)
                self.assertEqual(result["provenance"]["sourceTreeSha256"], fixture.analysis["input"]["sourceTreeSha256"])
                (call,) = result["calls"]
                self.assertEqual(call["target"], fixture.target)
                self.assert_location(call["callSite"], fixture.call_site, "call-site")
                self.assert_location(call["declaration"], fixture.target_location, "declaration")

                with self.assertRaisesRegex(ValueError, r"^Source file inventory requires display approval for every path$"):
                    create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                 approval["analysisRunId"], include_source_files=True,
                                 approved_source_paths=index["input"]["displaySourcePaths"])

    def assert_locations_withheld(self, data, approval, fixture):
        code, result = self.invoke(data, approval, fixture.entry)
        self.assertEqual((code, result["status"], result["observation"]), (0, "PARTIAL", "NOT_COLLECTED"))
        self.assertIn("SOURCE_PATH_PROVENANCE_UNAVAILABLE", result["reasons"])
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
        (edge,) = result["calls"]
        self.assertEqual(edge["target"], fixture.target)
        for location in (result["entryDeclaration"], edge["callSite"], edge["declaration"]):
            self.assertEqual(set(location), {"status", "reason"})
            self.assertEqual(location["status"], "PARTIAL")

    def test_safe_looking_paths_outside_the_published_tree_stay_partial(self):
        fixture = self.fixtures["nested"][0]
        analysis = deepcopy(fixture.analysis)
        path = "generated/Other.java"
        self.assertFalse((fixture.source_root / path).exists())
        parser = analysis["tools"]["javaparser"]
        for field in ("methods", "calls", "unresolved", "excluded"):
            for record in parser[field]:
                if record.get("source") == fixture.call_site[0]:
                    record["source"] = path
        index, approval = self.publish_without_inventory(fixture, analysis=analysis)
        code, result = self.invoke(canonical(index), approval, fixture.entry, withhold=(path.encode(),))
        self.assertEqual((code, result["status"], result["observation"]), (0, "PARTIAL", "NOT_COLLECTED"))
        self.assertEqual(result["reasons"], ["CALL_SITE_LOCATION_UNAVAILABLE", "ENTRY_DECLARATION_UNAVAILABLE"])
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
        self.assertEqual(result["entryDeclaration"], {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"})
        (call,) = result["calls"]
        self.assertEqual(call["target"], fixture.target)
        self.assertEqual(call["callSite"], {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})
        self.assert_location(call["declaration"], fixture.target_location, "declaration")

    def test_unconfirmed_source_manifests_withhold_all_locations(self):
        fixture = self.fixtures["nested"][0]
        listed = fixture.index["input"]["sourceFiles"]
        index = deepcopy(fixture.index)
        for source_files in ([], listed[1:], listed + listed[:1],
                             [{"sha256": listed[0]["sha256"]}, *listed[1:]],
                             [{"path": listed[0]["path"]}, *listed[1:]],
                             [dict(listed[0], sha256="0" * 64), *listed[1:]]):
            with self.subTest(source_files=source_files):
                index["input"]["sourceFiles"] = source_files
                data, approval = self.repin(index, fixture)
                self.assert_locations_withheld(data, approval, fixture)
                self.assertEqual(self.lookup_target(index, fixture, approval), {
                    "status": "UNKNOWN", "reason": "INVALID_DECLARATION_LOCATION",
                })

    def test_present_source_inventory_requires_an_array(self):
        for layout, (fixture, _) in self.fixtures.items():
            for inventory in ({"path": fixture.call_site[0]}, None, "inventory", 1, False):
                with self.subTest(layout=layout, inventory=inventory):
                    index = deepcopy(fixture.index)
                    index["input"]["sourceFiles"] = inventory
                    data, approval = self.repin(index, fixture)
                    self.assert_refusal(self.invoke(data, approval, fixture.entry),
                                        "UNSUPPORTED", "INVALID_SOURCE_FILE_INVENTORY")
                    for require_source_paths in (False, True):
                        self.assertEqual(self.lookup_target(index, fixture, approval,
                                                            require_source_paths=require_source_paths), {
                            "status": "UNSUPPORTED", "reason": "INVALID_SOURCE_FILE_INVENTORY",
                        })

    def test_shared_lookup_rejects_unsafe_paths_even_when_listed_and_pinned(self):
        fixture = self.fixtures["nested"][0]
        for unsafe in ("/private/Prices.java", "src/../Prices.java", "C:Prices.java", r"src\Prices.java",
                       "src/Pri\u202eces.java"):
            with self.subTest(unsafe=unsafe):
                index = deepcopy(fixture.index)
                files = index["input"]["sourceFiles"]
                for row in files:
                    if row["path"] == fixture.target_location[0]:
                        row["path"] = unsafe
                tree_entries = sorted((row["path"], row["sha256"]) for row in files)
                index["input"]["sourceTreeSha256"] = sha(
                    "".join(f"{path}\0{digest}\n" for path, digest in tree_entries).encode()
                )
                (target,) = (row for row in index["staticEvidence"]["javaparser"]["methods"]
                             if all(row[key] == value for key, value in fixture.target.items()))
                target["source"] = unsafe
                data, approval = self.repin(index, fixture)
                expected = {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_LOCATION"}
                self.assertEqual(self.lookup_target(index, fixture, approval), expected)
                self.assertEqual(self.lookup_target(index, fixture, approval, require_source_paths=True), expected)
                code, result = self.invoke(data, approval, fixture.entry)
                self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                                 (0, "PARTIAL", approval["indexSha256"]))
                self.assertEqual(result["calls"][0]["declaration"], dict(expected, status="PARTIAL"))

    def identity_pins(self, fixture):
        return {field: fixture.approval[field] for field in ("buildIdentity", "analysisRunId", "indexSha256")}

    def test_unicode_module_approval_is_exact_and_unsafe_module_keys_are_rejected(self):
        fixture = self.fixtures["nested"][0]
        data = canonical(fixture.index)
        module = normalize("NFD", fixture.entry["module"])
        self.assertNotEqual(module, fixture.entry["module"])
        equivalent = dict(fixture.approval, buildIdentity=dict(fixture.approval["buildIdentity"], module=module))
        self.assert_refusal(self.invoke(data, equivalent, dict(fixture.entry, module=module)),
                            "MISMATCH", "BUILD_IDENTITY_MISMATCH")
        compressed = fixture.entry["module"].replace(" ", "")
        different = dict(fixture.approval, buildIdentity=dict(fixture.approval["buildIdentity"], module=compressed))
        self.assert_refusal(self.invoke(data, different, dict(fixture.entry, module=compressed)),
                            "MISMATCH", "BUILD_IDENTITY_MISMATCH")
        for invalid in ("::", ":/", ":회계:", ":회계::가격", ":회 계 :가격", ":회계: 가격", ":회계:가\t격",
                        ":회계:../가격", ":회계:..", ":회계:.", r":회계:가\격", ":회계:가\x1b격", ":회계:가\u202e격"):
            with self.subTest(module=invalid):
                self.assert_refusal(self.invoke(data, fixture.approval, dict(fixture.entry, module=invalid)),
                                    "UNSUPPORTED", "INVALID_METHOD_KEY")

    def test_refuses_genuine_republished_jar_and_different_approved_repository(self):
        for layout, (original, updated) in self.fixtures.items():
            with self.subTest(layout=layout):
                old_index, old_approval = self.publish_without_inventory(original)
                new_index, new_approval = self.publish_without_inventory(updated)
                old_build, new_build = old_approval["buildIdentity"], new_approval["buildIdentity"]
                self.assertEqual({field for field in old_build if old_build[field] != new_build[field]}, {"artifactSha256"})
                self.assertNotEqual(original.analysis["input"]["sourceTreeSha256"], updated.analysis["input"]["sourceTreeSha256"])
                self.assertEqual(old_approval["analysisRunId"], new_approval["analysisRunId"])
                self.assert_refusal(self.invoke(canonical(new_index), old_approval, original.entry),
                                    "MISMATCH", "BUILD_IDENTITY_MISMATCH")
                approval = dict(new_approval, buildIdentity=old_build)
                self.assert_refusal(self.invoke(canonical(new_index), approval, original.entry),
                                    "MISMATCH", "BUILD_IDENTITY_MISMATCH")
                approval = dict(old_approval, buildIdentity=dict(old_build, repository="other/approved"))
                self.assert_refusal(self.invoke(canonical(old_index), approval, original.entry),
                                    "MISMATCH", "BUILD_IDENTITY_MISMATCH")

    def test_repository_port_is_part_of_the_exact_approval(self):
        fixture = self.fixtures["nested"][0]
        build = fixture.approval["buildIdentity"]
        other_port = dict(build, repository=build["repository"].replace(":8443", ":443"))
        approval = dict(fixture.approval, buildIdentity=other_port)
        self.assert_refusal(self.invoke(canonical(fixture.index), approval, fixture.entry),
                            "MISMATCH", "BUILD_IDENTITY_MISMATCH")

    def test_refuses_credentials_local_paths_and_malformed_ports_as_repository_identities(self):
        fixture = self.fixtures["flat"][0]
        for repository in ("https://user:synthetic@code.example.org:8443/finance/ledger",
                           "https://@code.example.org:8443/finance/ledger",
                           "https://code.example.org:8443/finance/ledger?", "/private/finance/ledger",
                           "C:ledger", "file:///private/finance/ledger",
                           "https://code.example.org:/finance/ledger", "https://code.example.org:65536/finance/ledger",
                           "https://code.example.org:8443/finance/../ledger"):
            with self.subTest(repository=repository):
                index = deepcopy(fixture.index)
                build = dict(index["buildIdentity"], repository=repository)
                index["buildIdentity"] = build
                data, approval = self.repin(index, fixture)
                self.assert_refusal(self.invoke(data, dict(approval, buildIdentity=build), fixture.entry),
                                    "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_rejects_independent_pin_changes_and_missing_provenance(self):
        fixture = self.fixtures["flat"][0]
        data, approval, method = canonical(fixture.index), fixture.approval, fixture.entry
        for field, value, reason in (("analysisRunId", "other-run", "ANALYSIS_RUN_MISMATCH"),
                                     ("indexSha256", "a" * 64, "INDEX_DIGEST_MISMATCH")):
            self.assert_refusal(self.invoke_in_process(data, dict(approval, **{field: value}), method), "MISMATCH", reason)
        for field in ("buildIdentity", "analysisRunId", "indexSha256"):
            without_pin = {name: value for name, value in approval.items() if name != field}
            self.assert_refusal(self.invoke_in_process(data, without_pin, method), "UNKNOWN", "INDEX_APPROVAL_NOT_PROVIDED")
        index = deepcopy(fixture.index)
        del index["input"]["sourceTreeSha256"]
        data, allowed = self.repin(index, fixture)
        self.assert_refusal(self.invoke_in_process(data, allowed, method), "UNKNOWN", "INVALID_INDEX_PROVENANCE")
        tampered = deepcopy(fixture.index)
        tampered["staticEvidence"]["javaparser"]["calls"] = []
        self.assert_refusal(self.invoke_in_process(canonical(tampered), approval, method), "UNKNOWN", "INVALID_METHOD_INDEX")
        self.assert_refusal(self.invoke_in_process(canonical(fixture.index), approval, dict(method, module="other")),
                            "MISMATCH", "METHOD_MODULE_MISMATCH")

    def test_classifies_missing_and_unsupported_provenance_before_comparing_pins(self):
        fixture = self.fixtures["flat"][0]
        for section, field in ((None, "analysisRunId"), ("config", "schema"), ("input", "sourceTreeSha256"),
                               ("input", "artifactSha256"), ("javaparser", "languageLevel")):
            with self.subTest(missing=field):
                index = deepcopy(fixture.index)
                metadata = index if section is None else (
                    index["staticEvidence"][section] if section == "javaparser" else index[section]
                )
                del metadata[field]
                self.assert_refusal(self.invoke_in_process(canonical(index), fixture.approval, fixture.entry),
                                    "UNKNOWN", "INVALID_METHOD_INDEX")
                data, _ = self.repin(index, fixture)
                self.assert_refusal(self.invoke_in_process(data, fixture.approval, fixture.entry),
                                    "UNKNOWN", "INVALID_INDEX_PROVENANCE")
        for field, unsupported, reason in (("schema", "jjamtong.methods.v2", "UNSUPPORTED_ANALYSIS_SCHEMA"),
                                           ("languageLevel", "JAVA_11", "UNSUPPORTED_JAVAPARSER_LANGUAGE_LEVEL")):
            for value in ([], {}, 21, True, None, "", unsupported):
                with self.subTest(field=field, value=value):
                    index = deepcopy(fixture.index)
                    metadata = index["config"] if field == "schema" else index["staticEvidence"]["javaparser"]
                    metadata[field] = value
                    data, approval = self.repin(index, fixture)
                    for pinned in (approval, fixture.approval):
                        self.assert_refusal(self.invoke_in_process(data, pinned, fixture.entry), "UNSUPPORTED", reason)

    def test_distinguishes_missing_exclusions_from_an_explicit_empty_list(self):
        for layout, (fixture, _) in self.fixtures.items():
            with self.subTest(layout=layout):
                index = deepcopy(fixture.index)
                del index["config"]["scope"]["excludedPackages"]
                data, approval = self.repin(index, fixture)
                self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry), "UNKNOWN", "INVALID_INDEX_PROVENANCE")

        # This publication's diagnostics are for classes outside the included
        # package. Removing an unused exclusion leaves those facts valid.
        fixture = self.fixtures["nested"][0]
        index = deepcopy(fixture.index)
        index["config"]["scope"]["excludedPackages"] = []
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.entry)
        self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                         (0, "FOUND", approval["indexSha256"]))
        self.assertEqual(result["provenance"]["configSha256"], index["configSha256"])
        (edge,) = result["calls"]
        self.assertEqual(edge["target"], fixture.target)

    def test_mandatory_index_and_provenance_fields_distinguish_absence_from_wrong_type(self):
        fixture = self.fixtures["flat"][0]
        index_reason = "INVALID_METHOD_INDEX"
        provenance_reason = "INVALID_INDEX_PROVENANCE"
        tool_fields = {"version": [], "algorithm": [], "entrypoints": {}, "reflectionPolicy": []}
        cases = (
            ((), {"methods": {"looks": "valid"}, "config": [], "buildIdentity": []}, index_reason),
            (("buildIdentity",), dict.fromkeys(fixture.approval["buildIdentity"], []), index_reason),
            ((), {"analysisRunId": [], "input": [], "provenance": [], "limitations": {},
                  "identityAssurance": []}, provenance_reason),
            (("input",), {field: [] for field in ("artifactSha256", "sourceTreeSha256", "classInputSha256",
                                                  "metadataInputSha256")}, provenance_reason),
            (("provenance",), {"adapterVersion": [], "javaVersion": [], "javaVendor": [],
                              "dependencyMode": [], "maximumBytecodeRelease": True}, provenance_reason),
            (("config",), {"scope": [], "adapter": [], "tools": []}, provenance_reason),
            (("config", "scope"), {"includePackage": [], "excludedPackages": {}}, provenance_reason),
            (("config", "tools"), {"javaparser": [], "wala": []}, provenance_reason),
            (("config", "tools", "javaparser"), tool_fields, provenance_reason),
            (("config", "tools", "wala"), tool_fields, provenance_reason),
            (("config", "tools", "wala", "entrypoints", 0), dict.fromkeys(KEY_FIELDS, []), provenance_reason),
            (("staticEvidence", "wala", "entrypoints", 0), dict.fromkeys(KEY_FIELDS, []), provenance_reason),
            (("staticEvidence", "javaparser"), {"version": []}, provenance_reason),
            (("staticEvidence", "wala"), tool_fields, provenance_reason),
        )
        for path, fields, reason in cases:
            for field, wrong in fields.items():
                states = [("absent", "UNKNOWN"), ("wrong type", "UNSUPPORTED")]
                if field not in {"algorithm", "entrypoints", "reflectionPolicy"}:
                    states.append(("null", "UNSUPPORTED"))
                for state, status in states:
                    with self.subTest(path=path, field=field, state=state):
                        index = deepcopy(fixture.index)
                        record = index
                        for part in path:
                            record = record[part]
                        if state == "absent":
                            del record[field]
                        else:
                            record[field] = wrong if state == "wrong type" else None
                        data, approval = self.repin(index, fixture, recompute_config="config" in index)
                        self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry), status, reason)

    def test_index_schema_and_javaparser_graph_fields_reject_wrong_types_without_a_graph(self):
        fixture = self.fixtures["nested"][0]
        for field, absent_reason, unsupported_reason in (
            ("schema", "INVALID_METHOD_INDEX", "EXPECTED_METHOD_INDEX_V1"),
            ("methods", "DECLARATIONS_NOT_PROVIDED", "EXPECTED_DECLARATION_LIST"),
            ("kind", "JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE", "INVALID_JAVAPARSER_CALL_EVIDENCE"),
            ("calls", "JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE", "INVALID_JAVAPARSER_CALL_EVIDENCE"),
        ):
            for state, status, reason in (("absent", "UNKNOWN", absent_reason),
                                          ("object", "UNSUPPORTED", unsupported_reason),
                                          ("null", "UNSUPPORTED", unsupported_reason)):
                with self.subTest(field=field, state=state):
                    index = deepcopy(fixture.index)
                    record = index if field == "schema" else index["staticEvidence"]["javaparser"]
                    if state == "absent":
                        del record[field]
                    else:
                        record[field] = {} if state == "object" else None
                    data, approval = self.repin(index, fixture)
                    self.assert_refusal(self.invoke_in_process(data, approval, fixture.empty), status, reason)

    def test_missing_unsupported_and_bad_digests_have_distinct_results(self):
        fixture = self.fixtures["nested"][0]
        for path, fields, reason in (
            ((), ("indexSha256", "configSha256"), "INVALID_METHOD_INDEX"),
            (("buildIdentity",), ("artifactSha256",), "INVALID_METHOD_INDEX"),
            (("input",), ("artifactSha256", "classInputSha256", "metadataInputSha256", "sourceTreeSha256"),
             "INVALID_INDEX_PROVENANCE"),
        ):
            for field in fields:
                for state, value, status in (("absent", None, "UNKNOWN"), ("object", {}, "UNSUPPORTED"),
                                             ("short", "bad", "UNKNOWN"), ("non-hex", "x" * 64, "UNKNOWN")):
                    with self.subTest(path=path, field=field, state=state):
                        index = deepcopy(fixture.index)
                        record = index[path[0]] if path else index
                        if state == "absent":
                            del record[field]
                        else:
                            record[field] = value
                        if field == "indexSha256":
                            data, approval = canonical(index), fixture.approval
                        else:
                            data, approval = self.repin(index, fixture, recompute_config=False)
                        self.assert_refusal(self.invoke_in_process(data, approval, fixture.empty), status, reason)

    def test_invalid_package_scope_cannot_confirm_an_empty_call_list(self):
        supplementary_name = "\U00010400" * 256
        cases = (
            ("includePackage", "invalid..scope", "UNKNOWN"),
            ("includePackage", "a" * 257, "UNKNOWN"),
            ("excludedPackages", ["not a Java package!"], "UNKNOWN"),
            ("excludedPackages", ["trailing.dot."], "UNKNOWN"),
            ("excludedPackages", ["prefix.9start"], "UNKNOWN"),
            ("excludedPackages", ["ignored\u200dcharacter"], "UNKNOWN"),
            ("excludedPackages", [supplementary_name + "a"], "UNKNOWN"),
            ("excludedPackages", [f"unrelated.pkg{number}" for number in range(257)], "UNKNOWN"),
            ("excludedPackages", [None], "UNSUPPORTED"),
            ("excludedPackages", [1], "UNSUPPORTED"),
        )
        for layout, (fixture, _) in self.fixtures.items():
            code, result = self.invoke_in_process(canonical(fixture.index), fixture.approval, fixture.empty)
            self.assertEqual((code, result["status"], result["calls"]), (0, "EMPTY", []))
            self.assertEqual(result["provenance"]["indexSha256"], fixture.approval["indexSha256"])
            for field, value, status in cases:
                with self.subTest(layout=layout, field=field, value=value):
                    index = deepcopy(fixture.index)
                    if field == "excludedPackages" and len(value) < 257:
                        value = index["config"]["scope"][field] + value
                    index["config"]["scope"][field] = value
                    data, approval = self.repin(index, fixture)
                    self.assert_refusal(self.invoke_in_process(data, approval, fixture.empty), status,
                                        "INVALID_INDEX_PROVENANCE")
                    target = self.lookup_target(index, fixture, approval)
                    self.assertEqual(target, {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"})
                    analysis = dict(fixture.analysis, scope=index["config"]["scope"])
                    with self.assertRaises(ValueError):
                        create_index(analysis, fixture.analysis["metadata"], fixture.artifact,
                                     fixture.source_root, fixture.approval["analysisRunId"], include_source_files=True)

    def test_scope_boundaries_match_a_real_publication(self):
        fixture = self.fixtures["flat"][0]
        include = fixture.analysis["scope"]["includePackage"]
        exclusions = [*fixture.analysis["scope"]["excludedPackages"], "\U00010400" * 256,
                      "other.$A\u0301_1", *(f"unused.pkg{number}" for number in range(253))]
        self.assertEqual(len(exclusions), 256)
        with TemporaryDirectory(prefix="static-call-map-scope-") as directory:
            root = Path(directory)
            self.java.deadline = monotonic() + 45
            args = ("-XX:ActiveProcessorCount=2", "-XX:+UseSerialGC", "-Xmx768m", f"-Djava.io.tmpdir={root}",
                    "-cp", self.java.cp, "io.jjamtong.analysis.Main", "--source-root", fixture.source_root,
                    "--artifact", fixture.artifact, "--metadata", fixture.artifact.with_name("manifest.json"),
                    "--module", fixture.entry["module"], "--entrypoint", fixture.entry["class"],
                    "--include-package", include + ".")
            for packages, error in ((["not a Java package!"], "invalid package scope"),
                                    (["\U00010400" * 257], "invalid package scope"),
                                    (exclusions + ["unused.overflow"], "too many excluded packages")):
                with self.subTest(error=error):
                    denied = root / "denied.json"
                    flags = [value for package in packages for value in ("--exclude-package", package)]
                    with self.assertRaisesRegex(AssertionError, error):
                        self.java.run("java", *args, *flags, "--output", denied)
                    self.assertFalse(denied.exists())
            publication = root / "published.json"
            flags = [value for package in exclusions for value in ("--exclude-package", package + ".")]
            self.java.run("java", *args, *flags, "--output", publication)
            analysis = json.loads(publication.read_bytes())
        self.assertEqual(analysis["scope"], {"includePackage": include, "excludedPackages": sorted(exclusions)})
        index = create_index(analysis, analysis["metadata"], fixture.artifact, fixture.source_root, "scope-boundary",
                             include_source_files=True, approved_source_paths=fixture.index["input"]["displaySourcePaths"])
        approval = dict(fixture.approval, analysisRunId="scope-boundary", indexSha256=index["indexSha256"])
        code, result = self.invoke(canonical(index), approval, fixture.empty)
        self.assertEqual((code, result["status"], result["calls"]), (0, "EMPTY", []))
        self.assertEqual(result["provenance"], {
            "analyzer": "javaparser", "analyzerVersion": self.versions["javaparser"],
            "adapterVersion": analysis["provenance"]["adapterVersion"], "analysisRunId": "scope-boundary",
            "indexSha256": approval["indexSha256"], "configSha256": sha(canonical(index["config"])),
            "sourceTreeSha256": analysis["input"]["sourceTreeSha256"], "buildIdentity": approval["buildIdentity"],
        })

    def test_matching_unknown_versions_do_not_supply_provenance(self):
        fixture = self.fixtures["nested"][0]
        for component in ("adapter", "javaparser", "wala"):
            for version in ("unknown", "unspecified"):
                with self.subTest(component=component, version=version):
                    index = deepcopy(fixture.index)
                    if component == "adapter":
                        index["config"]["adapter"] = index["provenance"]["adapterVersion"] = version
                    else:
                        index["config"]["tools"][component]["version"] = version
                        index["staticEvidence"][component]["version"] = version
                    data, approval = self.repin(index, fixture)
                    self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry), "UNKNOWN",
                                        "INVALID_INDEX_PROVENANCE")
                    location = self.lookup_target(index, fixture, approval, require_display_approval=True)
                    if component == "wala":
                        # The declaration result carries JavaParser provenance.
                        self.assertEqual(location["status"], "MATCHED")
                    else:
                        self.assertEqual(location, {"status": "UNKNOWN",
                                                    "reason": "SOURCE_LABEL_DISPLAY_UNAVAILABLE"})

    def test_requires_producer_runtime_and_input_provenance(self):
        fixture = self.fixtures["flat"][0]
        for section, field, invalid in (
            ("provenance", "javaVersion", "unknown"),
            ("provenance", "javaVersion", "synthetic-version"),
            ("provenance", "javaVersion", "22.0.1"),
            ("provenance", "javaVendor", "unspecified"),
            ("provenance", "maximumBytecodeRelease", 100),
            ("provenance", "maximumBytecodeRelease", 21),
            ("provenance", "dependencyMode", ""),
            ("provenance", "dependencyMode", "incompatible-mode"),
            ("provenance", "dependencyMode", "boot-nested-libraries-from-exact-artifact"),
            ("input", "classInputSha256", "a" * 64),
            ("input", "metadataInputSha256", "invalid"),
            ("javaparser", "languageLevel", "JAVA_21"),
        ):
            for missing in (True, False):
                with self.subTest(field=field, missing=missing):
                    index = deepcopy(fixture.index)
                    record = index["staticEvidence"][section] if section == "javaparser" else index[section]
                    if missing:
                        del record[field]
                    else:
                        record[field] = invalid
                    data, approval = self.repin(index, fixture)
                    self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry),
                                        "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_malformed_source_symbols_are_omitted_from_terminal_output(self):
        for layout, (fixture, _) in self.fixtures.items():
            for field, payload in (("name", "syntheticLeak=1234"),
                                   ("class", fixture.target["class"] + "=syntheticLeak"),
                                   ("descriptor", "(LsyntheticLeak=1234;)I")):
                with self.subTest(layout=layout, field=field):
                    index = deepcopy(fixture.index)
                    calls = index["staticEvidence"]["javaparser"]["calls"]
                    (call,) = (row for row in calls if row["caller"] == fixture.entry)
                    call["target"][field] = payload
                    data, approval = self.repin(index, fixture)
                    code, result = self.invoke(data, approval, fixture.entry)
                    self.assertEqual((code, result["status"], result["observation"], result["calls"], result["reasons"]),
                                     (0, "PARTIAL", "NOT_COLLECTED", [],
                                      ["TARGET_IDENTITY_UNAVAILABLE_OR_OUTSIDE_SCOPE"]))
                    self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
                    self.assertNotIn("syntheticLeak", json.dumps(result))

    def test_does_not_publish_paths_embedded_in_metadata(self):
        fixture = self.fixtures["flat"][0]
        for path in ("/private/local-output", "release /private/local-output", "release-C:/private/local-output",
                     "release/../local-output"):
            with self.subTest(field="build", path=path):
                index = deepcopy(fixture.index)
                index["buildIdentity"]["build"] = path
                data, approval = self.repin(index, fixture)
                approval["buildIdentity"] = index["buildIdentity"]
                self.assert_refusal(self.invoke(data, approval, fixture.entry), "UNKNOWN", "INVALID_INDEX_PROVENANCE")
                self.assert_refusal(self.invoke(data, fixture.approval, fixture.entry),
                                    "MISMATCH", "BUILD_IDENTITY_MISMATCH")

            with self.subTest(field="adapterVersion", path=path):
                index = deepcopy(fixture.index)
                index["config"]["adapter"] = path
                index["provenance"]["adapterVersion"] = path
                data, approval = self.repin(index, fixture)
                self.assert_refusal(self.invoke(data, approval, fixture.entry), "UNKNOWN", "INVALID_INDEX_PROVENANCE")

            with self.subTest(field="analyzerVersion", path=path):
                index = deepcopy(fixture.index)
                index["config"]["tools"]["javaparser"]["version"] = path
                index["staticEvidence"]["javaparser"]["version"] = path
                data, approval = self.repin(index, fixture)
                self.assert_refusal(self.invoke(data, approval, fixture.entry), "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_distinguishes_confirmed_empty_unresolved_and_truncated(self):
        fixture = self.fixtures["nested"][0]
        data = canonical(fixture.index)
        self.assertTrue(any(row.get("caller") == fixture.deferred and row["reason"] == "method-reference-not-expanded"
                            for row in fixture.analysis["tools"]["javaparser"]["unresolved"]))
        for method, status, reasons in ((fixture.empty, "EMPTY", []),
                                        (fixture.deferred, "PARTIAL", ["UNRESOLVED_CALL_OR_DECLARATION"]),
                                        (fixture.many, "PARTIAL", ["CALL_LIMIT_REACHED"])):
            with self.subTest(method=method):
                code, result = self.invoke(data, fixture.approval, method)
                self.assertEqual((code, result["status"], result["reasons"]), (0, status, reasons))
                self.assertEqual(result["provenance"]["indexSha256"], fixture.approval["indexSha256"])
                self.assertEqual(result["observation"], "NOT_COLLECTED")
                self.assertEqual(len(result["calls"]), 20 if method == fixture.many else 0)
        self.assertEqual(len({call["callSite"]["line"] for call in result["calls"]}), 20)
        self.assert_refusal(self.invoke(data, fixture.approval, dict(fixture.empty, name="missing")),
                            "UNKNOWN", "DECLARATION_NOT_INDEXED")

    def test_empty_is_limited_to_published_calls_when_a_constructor_delegates(self):
        fixture = self.fixtures["flat"][0]
        owner = fixture.nested_empty["class"].rsplit("$", 1)[0]
        constructor = dict(fixture.entry, **{"class": owner, "name": "<init>", "descriptor": "()V"})
        parser = fixture.analysis["tools"]["javaparser"]
        (declaration,) = (row for row in parser["methods"] if all(row[key] == constructor[key] for key in KEY_FIELDS))
        lines = (fixture.source_root / declaration["source"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[declaration["line"]].strip(), "this(12);")
        for field in ("calls", "unresolved", "excluded"):
            self.assertFalse(any(row.get("caller") == constructor for row in parser[field]))

        code, result = self.invoke(canonical(fixture.index), fixture.approval, constructor, withhold=(b"this(12)",))
        self.assertEqual((code, result["status"], result["observation"]), (0, "EMPTY", "NOT_COLLECTED"))
        self.assertEqual(result["entry"], constructor)
        self.assertEqual(result["calls"], [])
        self.assertEqual({field: result["provenance"][field] for field in fixture.approval}, fixture.approval)
        self.assert_location(result["entryDeclaration"], (declaration["source"], declaration["line"]), "declaration")

    def test_identical_calls_on_one_line_share_one_published_row(self):
        fixture = self.fixtures["nested"][0]
        parser = fixture.analysis["tools"]["javaparser"]
        rows = [row for row in parser["calls"] if row["caller"] == fixture.many]
        self.assertEqual(len(rows), 22)
        self.assertEqual(len({(row["source"], row["line"]) for row in rows}), 21)
        first = min(rows, key=lambda row: row["line"])
        repeated = [row for row in rows if row["line"] == first["line"]]
        self.assertEqual(len(repeated), 2)
        self.assertEqual(len({row["column"] for row in repeated}), 2)
        self.assertTrue(all(row["target"] == fixture.target for row in repeated))
        code, result = self.invoke(canonical(fixture.index), fixture.approval, fixture.many)
        self.assertEqual((code, result["status"], result["reasons"], result["provenance"]["indexSha256"]),
                         (0, "PARTIAL", ["CALL_LIMIT_REACHED"], fixture.approval["indexSha256"]))
        self.assertEqual(len(result["calls"]), 20)
        self.assertEqual(len({edge["callSite"]["line"] for edge in result["calls"]}), 20)
        (edge,) = (edge for edge in result["calls"] if edge["callSite"]["line"] == first["line"])
        self.assertEqual(edge["target"], fixture.target)
        self.assert_location(edge["callSite"], (first["source"], first["line"]), "call-site")

    def test_call_limit_counts_distinct_rows_in_both_moved_layouts(self):
        for layout, fixture in self.moved.items():
            data = canonical(fixture.index)
            manifest = json.loads(fixture.artifact.with_name("manifest.json").read_bytes())
            hidden_path = fixture.call_site[0]
            paths = [row["path"] for row in manifest["sourceFiles"] if row["path"] != hidden_path]
            hidden = create_index(fixture.analysis, manifest, fixture.artifact, fixture.source_root,
                                  fixture.approval["analysisRunId"], approved_source_paths=paths)
            hidden_data = canonical(hidden)
            hidden_pins = dict(fixture.approval, indexSha256=hidden["indexSha256"])
            withheld = (os.fsencode(hidden_path), b'"column"', b'"callLineGroup"', b'"sourceGroup"')
            self.assertNotIn(withheld[0], hidden_data)
            hidden_rows = hidden["staticEvidence"]["javaparser"]["calls"]
            unavailable = {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"}
            with self.subTest(layout=layout, method="atCallLimit"):
                entry = dict(fixture.empty, name="atCallLimit")
                parser = fixture.analysis["tools"]["javaparser"]
                rows = [row for row in parser["calls"] if row["caller"] == entry]
                self.assertEqual(len(rows), 21)
                expected = list(dict.fromkeys((row["source"], row["line"]) for row in rows))
                self.assertEqual(len(expected), 20)
                code, result = self.invoke(data, fixture.approval, entry)
                self.assertEqual((code, result["status"], result["reasons"]), (0, "FOUND", []))
                self.assertEqual([(edge["callSite"]["source"], edge["callSite"]["line"])
                                  for edge in result["calls"]], expected)
                self.assertTrue(all(edge["target"] == fixture.entry for edge in result["calls"]))
                code, screened = self.invoke(hidden_data, hidden_pins, entry, bytecode="launcher", withhold=withheld)
                self.assertEqual((code, screened["status"], len(screened["calls"])), (0, "PARTIAL", 20))
                self.assertNotIn("CALL_LIMIT_REACHED", screened["reasons"])
                self.assertTrue(all(edge["callSite"] == unavailable and edge["target"] == fixture.entry
                                    for edge in screened["calls"]))
            with self.subTest(layout=layout, method="distinctTargets"):
                entry = dict(fixture.empty, name="distinctTargets")
                raw_calls = [row for row in fixture.analysis["tools"]["javaparser"]["calls"] if row["caller"] == entry]
                self.assertEqual(len(raw_calls), 22)
                self.assertEqual(len({row["column"] for row in raw_calls}), 21)
                self.assertEqual({row["source"] for row in raw_calls}, {hidden_path})
                first_line, second_line = sorted({row["line"] for row in raw_calls})
                code, result = self.invoke(data, fixture.approval, entry)
                self.assertEqual((code, result["status"], result["reasons"]), (0, "FOUND", []))
                expected = [("start", first_line), ("idle", first_line), ("start", second_line)]
                self.assertCountEqual([(edge["target"]["name"], edge["callSite"]["line"]) for edge in result["calls"]],
                                      expected)
                screened_rows = [row for row in hidden_rows if row["caller"] == entry]
                self.assertEqual(len(screened_rows), len(raw_calls))
                self.assertTrue(all(not ({"source", "line", "column"} & row.keys()) for row in screened_rows))
                code, screened = self.invoke(hidden_data, hidden_pins, entry, bytecode="launcher", withhold=withheld)
                self.assertEqual((code, screened["status"], screened["reasons"]), (0, "PARTIAL", [
                    "CALL_SITE_LOCATION_UNAVAILABLE", "ENTRY_DECLARATION_UNAVAILABLE", "TARGET_DECLARATION_UNAVAILABLE",
                ]))
                self.assertEqual([edge["target"] for edge in screened["calls"]],
                                 [edge["target"] for edge in result["calls"]])
                self.assertEqual([edge["callSite"] for edge in screened["calls"]], [unavailable] * 3)

    def test_empty_publication_call_inventory_cannot_confirm_a_method_has_no_calls(self):
        for layout, (fixture, _) in self.fixtures.items():
            index = deepcopy(fixture.index)
            calls = index["staticEvidence"]["javaparser"]["calls"]
            self.assertTrue(any(row["caller"] == fixture.entry for row in calls))
            self.assertFalse(any(row["caller"] == fixture.empty for row in calls))
            code, result = self.invoke_in_process(canonical(fixture.index), fixture.approval, fixture.empty)
            self.assertEqual((code, result["status"], result["calls"], result["reasons"]), (0, "EMPTY", [], []))
            self.assertEqual(result["provenance"], {
                **self.identity_pins(fixture), "analyzer": "javaparser", "analyzerVersion": self.versions["javaparser"],
                "adapterVersion": fixture.analysis["provenance"]["adapterVersion"],
                "configSha256": fixture.index["configSha256"],
                "sourceTreeSha256": fixture.analysis["input"]["sourceTreeSha256"],
            })
            calls.clear()
            data, repinned = self.repin(index, fixture)
            for method in (fixture.entry, fixture.empty):
                with self.subTest(layout=layout, method=method):
                    self.assert_refusal(self.invoke_in_process(data, repinned, method),
                                        "UNKNOWN", "JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE")
                    self.assert_refusal(self.invoke_in_process(data, fixture.approval, method),
                                        "MISMATCH", "INDEX_DIGEST_MISMATCH")

    def test_diagnostics_from_another_module_prevent_a_confirmed_empty_result(self):
        fixture = self.fixtures["flat"][0]
        for field, owner_field in (("unresolved", "caller"), ("excluded", "method")):
            with self.subTest(field=field):
                index = deepcopy(fixture.index)
                index["staticEvidence"]["javaparser"][field].append({
                    owner_field: dict(fixture.empty, module="other:module"), "reason": "unverified attribution",
                })
                data, approval = self.repin(index, fixture)
                code, result = self.invoke_in_process(data, approval, fixture.empty)
                self.assertEqual((code, result["status"], result["observation"], result["calls"], result["reasons"]),
                                 (0, "PARTIAL", "NOT_COLLECTED", [], ["DIAGNOSTIC_OWNER_MODULE_MISMATCH"]))
                self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_malformed_diagnostic_ownership_prevents_a_confirmed_empty_result(self):
        fixture = self.fixtures["flat"][0]
        producer_row = next(row for row in fixture.analysis["tools"]["javaparser"]["unresolved"]
                            if row.get("caller") == fixture.deferred)
        self.assertEqual(producer_row["reason"], "method-reference-not-expanded")
        invalid = dict(fixture.empty, descriptor="invalid")
        no_caller = {key: value for key, value in producer_row.items() if key != "caller"}
        cases = (
            no_caller,
            dict(no_caller, method=fixture.entry),
            dict(producer_row, method=fixture.empty),
            dict(producer_row, caller=fixture.empty, method=fixture.deferred),
            dict(producer_row, method=invalid),
            dict(producer_row, caller=None, method=fixture.deferred),
            dict(producer_row, method=fixture.deferred),
            dict(producer_row, target=fixture.target),
        )
        for number, row in enumerate(cases):
            with self.subTest(diagnostic=row):
                index = deepcopy(fixture.index)
                diagnostics = index["staticEvidence"]["javaparser"]["unresolved"]
                diagnostics[diagnostics.index(producer_row)] = row
                data, approval = self.repin(index, fixture)
                invoke = self.invoke if number == 0 else self.invoke_in_process
                self.assert_refusal(invoke(data, fixture.approval, fixture.deferred),
                                    "MISMATCH", "INDEX_DIGEST_MISMATCH")
                for selected in (fixture.deferred, fixture.empty):
                    code, result = invoke(data, approval, selected)
                    self.assertEqual((code, result["status"], result["observation"], result["calls"], result["reasons"]),
                                     (0, "PARTIAL", "NOT_COLLECTED", [], ["DIAGNOSTIC_OWNER_INVALID"]))
                    self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_native_declaration_diagnostic_matches_the_producer_and_method_flags(self):
        fixture = self.fixtures["nested"][0]
        index = deepcopy(fixture.index)
        diagnostics = index["staticEvidence"]["javaparser"]["unresolved"]
        (native,) = (row for row in diagnostics if row["reason"] == "native-body-unavailable")
        self.assertEqual(set(native), {"method", "reason"})
        code, result = self.invoke_in_process(canonical(index), fixture.approval, native["method"])
        self.assertEqual((code, result["status"], result["reasons"], result["calls"]),
                         (0, "PARTIAL", ["ENTRY_BODY_UNAVAILABLE", "UNRESOLVED_CALL_OR_DECLARATION"], []))
        self.assertEqual(result["provenance"]["indexSha256"], fixture.approval["indexSha256"])

        native["method"] = fixture.empty
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.empty)
        self.assertEqual((code, result["status"], result["reasons"], result["calls"]),
                         (0, "PARTIAL", ["DIAGNOSTIC_OWNER_UNVERIFIED"], []))
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_diagnostic_owner_must_be_in_scope_and_in_the_javaparser_inventory(self):
        for variant in ("unknown overload", "WALA only", "outside scope"):
            with self.subTest(variant=variant):
                fixture = self.fixtures["nested" if variant == "outside scope" else "flat"][0]
                index = deepcopy(fixture.index)
                parser = index["staticEvidence"]["javaparser"]
                diagnostic = next(row for row in parser["unresolved"] if row.get("caller") == fixture.deferred)
                selected = fixture.empty
                if variant == "unknown overload":
                    diagnostic["caller"] = dict(fixture.deferred, descriptor="(I)Ljava/lang/Runnable;")
                    selected = fixture.deferred
                elif variant == "WALA only":
                    parser["methods"] = [row for row in parser["methods"]
                                         if any(row[field] != value for field, value in fixture.deferred.items())]
                    self.assertTrue(any(all(row[field] == value for field, value in fixture.deferred.items())
                                        for row in index["staticEvidence"]["wala"]["methods"]))
                else:
                    diagnostic["caller"] = fixture.target
                    excluded_class = fixture.target["class"]
                    index["config"]["scope"]["excludedPackages"].append(excluded_class)
                    parser["calls"] = [row for row in parser["calls"] if row["caller"]["class"] != excluded_class]
                data, approval = self.repin(index, fixture)
                code, result = self.invoke_in_process(data, approval, selected)
                self.assertEqual(code, 0, result)
                self.assertEqual((code, result["status"], result["observation"], result["calls"], result["reasons"]),
                                 (0, "PARTIAL", "NOT_COLLECTED", [], ["DIAGNOSTIC_OWNER_UNVERIFIED"]))
                self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_call_with_unverified_owner_prevents_a_confirmed_empty_result(self):
        fixture = self.fixtures["flat"][0]
        index = deepcopy(fixture.index)
        parser = index["staticEvidence"]["javaparser"]
        call = next(row for row in parser["calls"] if row["caller"] == fixture.entry)
        call["caller"] = dict(fixture.entry, descriptor="(I)I")
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.entry)
        self.assertEqual((code, result["status"], result["observation"], result["calls"], result["reasons"]),
                         (0, "PARTIAL", "NOT_COLLECTED", [], ["CALLER_IDENTITY_UNAVAILABLE"]))
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_bodyless_declaration_can_be_a_target_but_cannot_own_a_call(self):
        for layout, (fixture, _) in self.fixtures.items():
            with self.subTest(layout=layout):
                index = deepcopy(fixture.index)
                parser = index["staticEvidence"]["javaparser"]
                (bodyless,) = (row for row in parser["methods"]
                               if all(row[key] == value for key, value in fixture.bodyless.items()))
                self.assertIs(bodyless["abstract"], True)
                self.assertIs(bodyless["hasBody"], False)
                self.assertIn(fixture.bodyless, index["methods"])
                code, original = self.invoke_in_process(canonical(index), fixture.approval, fixture.abstract_dispatch)
                self.assertEqual((code, original["status"], original["provenance"]["indexSha256"]),
                                 (0, "FOUND", fixture.approval["indexSha256"]))
                (edge,) = original["calls"]
                self.assertEqual(edge["target"], fixture.bodyless)
                self.assert_location(edge["declaration"], (bodyless["source"], bodyless["line"]), "declaration")

                (call,) = (row for row in parser["calls"] if row["caller"] == fixture.entry)
                call["caller"] = fixture.bodyless
                self.assertEqual(call["source"], bodyless["source"])
                data, approval = self.repin(index, fixture)
                self.assert_refusal(self.invoke_in_process(data, fixture.approval, fixture.entry),
                                    "MISMATCH", "INDEX_DIGEST_MISMATCH")
                for method, reasons in ((fixture.entry, ["CALLER_BODY_UNAVAILABLE"]),
                                        (fixture.bodyless, ["CALLER_BODY_UNAVAILABLE", "ENTRY_BODY_UNAVAILABLE"])):
                    code, result = self.invoke_in_process(data, approval, method)
                    self.assertEqual((code, result["status"], result["observation"], result["calls"], result["reasons"]),
                                     (0, "PARTIAL", "NOT_COLLECTED", [], reasons))
                    self.assertEqual(result["provenance"],
                                     dict(original["provenance"], indexSha256=approval["indexSha256"]))

    def test_missing_body_evidence_does_not_confirm_a_caller(self):
        fixture = self.fixtures["flat"][0]
        index = deepcopy(fixture.index)
        parser = index["staticEvidence"]["javaparser"]
        (owner,) = (row for row in parser["methods"] if all(row[key] == value for key, value in fixture.entry.items()))
        self.assertIs(owner.pop("hasBody"), True)
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.entry)
        self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                         (0, "PARTIAL", [], ["CALLER_BODY_UNAVAILABLE", "ENTRY_BODY_UNAVAILABLE"]))
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_empty_result_requires_all_declaration_flags_to_be_boolean(self):
        fixture = self.fixtures["flat"][0]
        for field, malformed in (("hasBody", 1), ("abstract", 0), ("native", "true")):
            for missing in (True, False):
                with self.subTest(field=field, missing=missing):
                    index = deepcopy(fixture.index)
                    parser = index["staticEvidence"]["javaparser"]
                    (owner,) = (row for row in parser["methods"]
                                if all(row[key] == value for key, value in fixture.empty.items()))
                    self.assertIs(owner[field], field == "hasBody")
                    if missing:
                        del owner[field]
                    else:
                        owner[field] = malformed
                    data, approval = self.repin(index, fixture)
                    code, result = self.invoke_in_process(data, approval, fixture.empty)
                    self.assertEqual((code, result["status"], result["observation"], result["calls"], result["reasons"]),
                                     (0, "PARTIAL", "NOT_COLLECTED", [], ["ENTRY_BODY_UNAVAILABLE"]))
                    self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_bodyless_caller_cannot_hide_a_call_diagnostic(self):
        fixture = self.fixtures["nested"][0]
        index = deepcopy(fixture.index)
        parser = index["staticEvidence"]["javaparser"]
        (diagnostic,) = (row for row in parser["unresolved"] if row.get("caller") == fixture.deferred)
        diagnostic["caller"] = fixture.bodyless
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.deferred)
        self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                         (0, "PARTIAL", [], ["DIAGNOSTIC_OWNER_UNVERIFIED"]))
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_call_site_path_must_agree_with_its_caller_declaration(self):
        for layout, (fixture, _) in self.fixtures.items():
            with self.subTest(layout=layout):
                index = deepcopy(fixture.index)
                parser = index["staticEvidence"]["javaparser"]
                (call,) = (row for row in parser["calls"] if row["caller"] == fixture.entry)
                wrong_source = next(row["path"] for row in fixture.index["input"]["sourceFiles"]
                                    if row["path"] != fixture.call_site[0])
                call["source"] = wrong_source
                for display_approved in (True, False):
                    with self.subTest(display_approved=display_approved):
                        if not display_approved:
                            index["input"]["displaySourcePaths"].remove(wrong_source)
                        data, approval = self.repin(index, fixture)
                        code, result = self.invoke_in_process(data, approval, fixture.entry,
                                                   withhold=(json.dumps(wrong_source).encode(),))
                        self.assertEqual((code, result["status"], result["observation"], result["calls"],
                                          result["reasons"]),
                                         (0, "PARTIAL", "NOT_COLLECTED", [], ["CALL_SITE_SOURCE_MISMATCH"]))
                        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_call_reattributed_to_a_concrete_method_in_another_file_cannot_hide_original_call(self):
        fixture = self.fixtures["nested"][0]
        index = deepcopy(fixture.index)
        parser = index["staticEvidence"]["javaparser"]
        (call,) = (row for row in parser["calls"] if row["caller"] == fixture.entry)
        self.assertNotEqual(call["source"], fixture.target_location[0])
        call["caller"] = fixture.target
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.entry)
        self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                         (0, "PARTIAL", [], ["CALL_SITE_SOURCE_MISMATCH"]))
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_call_or_diagnostic_reattributed_to_a_later_method_in_the_same_file(self):
        for layout, (fixture, _) in self.fixtures.items():
            for field, original in (("calls", fixture.entry), ("unresolved", fixture.deferred),
                                    ("excluded", fixture.filtered)):
                with self.subTest(layout=layout, field=field):
                    index = deepcopy(fixture.index)
                    parser = index["staticEvidence"]["javaparser"]
                    (row,) = (row for row in parser[field] if row.get("caller") == original)
                    (recipient,) = (row for row in parser["methods"]
                                    if all(row[key] == value for key, value in fixture.empty.items()))
                    self.assertEqual(row["source"], recipient["source"])
                    self.assertLess(row["line"], recipient["line"])
                    row["caller"] = fixture.empty
                    data, approval = self.repin(index, fixture)
                    for selected in (original, fixture.empty):
                        code, result = self.invoke_in_process(data, approval, selected)
                        reason = "CALL_SITE_BEFORE_DECLARATION"
                        self.assertEqual((code, result["status"], result["entry"], result["observation"]),
                                         (0, "PARTIAL", selected, "NOT_COLLECTED"))
                        self.assertEqual(result["reasons"], [reason])
                        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
                        self.assertEqual(result["calls"], [])

    def test_earlier_method_cannot_hide_a_call_or_diagnostic_from_the_same_file(self):
        for layout, (fixture, _) in self.fixtures.items():
            for field, original in (("calls", fixture.many), ("unresolved", fixture.deferred),
                                    ("excluded", fixture.filtered)):
                with self.subTest(layout=layout, field=field):
                    earlier = fixture.empty if field == "calls" else fixture.entry
                    index = deepcopy(fixture.index)
                    parser = index["staticEvidence"]["javaparser"]
                    (recipient,) = (row for row in parser["methods"]
                                    if all(row[key] == value for key, value in earlier.items()))
                    changed = [row for row in parser[field] if row.get("caller") == original]
                    self.assertTrue(changed)
                    for row in changed:
                        self.assertEqual(row["source"], recipient["source"])
                        self.assertGreater(row["line"], recipient["line"])
                        row["caller"] = earlier
                    data, approval = self.repin(index, fixture)
                    self.assert_refusal(self.invoke_in_process(data, fixture.approval, original),
                                        "MISMATCH", "INDEX_DIGEST_MISMATCH")
                    code, result = self.invoke_in_process(data, approval, original)
                    self.assertEqual((code, result["status"], result["entry"], result["calls"], result["reasons"]),
                                     (0, "PARTIAL", original, [], ["CALL_SITE_AFTER_LATER_DECLARATION"]))
                    self.assertEqual(result["observation"], "NOT_COLLECTED")
                    self.assertEqual(result["provenance"], {
                        **self.identity_pins(fixture), "indexSha256": approval["indexSha256"],
                        "analyzer": "javaparser", "analyzerVersion": self.versions["javaparser"],
                        "adapterVersion": index["config"]["adapter"], "configSha256": index["configSha256"],
                        "sourceTreeSha256": index["input"]["sourceTreeSha256"],
                    })
                    if field == "calls":
                        code, result = self.invoke_in_process(data, approval, earlier)
                        self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                                         (0, "PARTIAL", [], ["CALL_SITE_AFTER_LATER_DECLARATION"]))
                        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_nested_sibling_declaration_bounds_attribution_in_produced_indexes(self):
        for layout, (original, _) in self.fixtures.items():
            for fixture, shared_line in ((original, False), (self.moved[layout], True)):
                with self.subTest(layout=layout, shared_line=shared_line):
                    index = fixture.index
                    parser = index["staticEvidence"]["javaparser"]
                    empty, sibling = (next(row for row in parser["methods"]
                                           if all(row[key] == value for key, value in method.items()))
                                      for method in (fixture.nested_empty, fixture.nested_caller))
                    (site,) = (row for row in parser["calls"] if row["caller"] == fixture.nested_caller)
                    self.assertEqual(empty["class"], sibling["class"])
                    self.assertEqual(empty["source"], sibling["source"])
                    self.assertEqual(site["source"], sibling["source"])
                    self.assertLess(empty["line"], sibling["line"])
                    if shared_line:
                        self.assertEqual(site["line"], sibling["line"])
                        status, reasons = "PARTIAL", ["CALLER_LOCATION_AMBIGUOUS"]
                    else:
                        self.assertGreater(site["line"], sibling["line"])
                        status, reasons = "EMPTY", []
                    code, result = self.invoke(canonical(index), fixture.approval, fixture.nested_empty)
                    self.assertEqual((code, result["status"], result["entry"], result["calls"], result["reasons"],
                                      result["observation"]),
                                     (0, status, fixture.nested_empty, [], reasons, "NOT_COLLECTED"))
                    self.assert_location(result["entryDeclaration"], (empty["source"], empty["line"]), "declaration")
                    self.assertEqual(result["provenance"], {
                        **fixture.approval, "analyzer": "javaparser", "analyzerVersion": self.versions["javaparser"],
                        "adapterVersion": index["config"]["adapter"], "configSha256": index["configSha256"],
                        "sourceTreeSha256": index["input"]["sourceTreeSha256"],
                    })

    def test_a_shared_boundary_line_cannot_rule_out_the_selected_diagnostic_owner(self):
        for layout, fixture in self.moved.items():
            with self.subTest(layout=layout):
                index = deepcopy(fixture.index)
                parser = index["staticEvidence"]["javaparser"]
                (diagnostic,) = (row for row in parser["unresolved"] if row.get("caller") == fixture.deferred)
                (owner,) = (row for row in parser["methods"]
                            if all(row[key] == value for key, value in fixture.deferred.items()))
                self.assertEqual((diagnostic["source"], diagnostic["line"]), (owner["source"], owner["line"]))
                diagnostic["caller"] = fixture.abstract_dispatch
                data, approval = self.repin(index, fixture)
                self.assert_refusal(self.invoke(data, fixture.approval, fixture.deferred),
                                    "MISMATCH", "INDEX_DIGEST_MISMATCH")
                code, result = self.invoke(data, approval, fixture.deferred)
                self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                                 (0, "PARTIAL", [], ["DIAGNOSTIC_OWNER_UNVERIFIED"]))
                self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
                self.assertEqual(result["observation"], "NOT_COLLECTED")

    def test_produced_call_site_is_displayed_on_the_next_declaration_line(self):
        for layout, fixture in self.moved.items():
            with self.subTest(layout=layout):
                caller = dict(fixture.entry, name="boundaryCaller")
                neighbor = dict(fixture.empty, name="boundaryNeighbor")
                parser = fixture.analysis["tools"]["javaparser"]
                (site,) = (row for row in parser["calls"] if row["caller"] == caller)
                (next_declaration,) = (row for row in parser["methods"]
                                       if all(row[key] == value for key, value in neighbor.items()))
                (target_declaration,) = (row for row in parser["methods"]
                                         if all(row[key] == value for key, value in fixture.entry.items()))
                source, line = site["source"], site["line"]
                self.assertEqual((source, line), (next_declaration["source"], next_declaration["line"]))
                self.assertIn("return 1 + start(); } static void boundaryNeighbor() {}",
                              (fixture.source_root / source).read_text(encoding="utf-8").splitlines()[line - 1])

                expected_provenance = {
                    **fixture.approval, "analyzer": "javaparser", "analyzerVersion": self.versions["javaparser"],
                    "adapterVersion": fixture.index["config"]["adapter"], "configSha256": fixture.index["configSha256"],
                    "sourceTreeSha256": fixture.index["input"]["sourceTreeSha256"],
                }
                for selected in (caller, neighbor):
                    with self.subTest(selected=selected):
                        code, result = self.invoke(canonical(fixture.index), fixture.approval, selected)
                        self.assertEqual((code, result["status"], result["entry"], result["reasons"],
                                          result["observation"], result["provenance"]),
                                         (0, "PARTIAL", selected, ["CALLER_LOCATION_AMBIGUOUS"],
                                          "NOT_COLLECTED", expected_provenance))
                        if selected == caller:
                            (call,) = result["calls"]
                            self.assertEqual((call["target"], call["kind"]), (fixture.entry, "declared-call"))
                            self.assert_location(call["callSite"], (source, line), "call-site")
                            self.assert_location(call["declaration"],
                                                 (target_declaration["source"], target_declaration["line"]),
                                                 "declaration")
                        else:
                            self.assertEqual(result["calls"], [])

    def test_produced_overloads_starting_on_one_line_are_both_uncertain(self):
        for layout, fixture in self.moved.items():
            with self.subTest(layout=layout):
                caller = dict(fixture.entry, name="compact", descriptor="(I)I")
                neighbor = dict(fixture.empty, name="compact")
                parser = fixture.analysis["tools"]["javaparser"]
                declarations = [row for row in parser["methods"]
                                if {field: row[field] for field in KEY_FIELDS} in (caller, neighbor)]
                self.assertEqual(len(declarations), 2)
                (site,) = (row for row in parser["calls"] if row["caller"] == caller)
                location = site["source"], site["line"]
                self.assertEqual({(row["source"], row["line"]) for row in declarations}, {location})
                for selected in (caller, neighbor):
                    with self.subTest(selected=selected):
                        code, result = self.invoke(canonical(fixture.index), fixture.approval, selected)
                        self.assertEqual((code, result["status"], result["entry"], result["reasons"],
                                          result["observation"]),
                                         (0, "PARTIAL", selected, ["CALLER_LOCATION_AMBIGUOUS"], "NOT_COLLECTED"))
                        self.assertEqual({field: result["provenance"][field] for field in fixture.approval},
                                         fixture.approval)
                        self.assert_location(result["entryDeclaration"], location, "declaration")
                        if selected == caller:
                            (edge,) = result["calls"]
                            self.assertEqual(edge["target"], fixture.entry)
                            self.assert_location(edge["callSite"], location, "call-site")
                        else:
                            self.assertEqual(result["calls"], [])

    def test_call_reattributed_on_the_next_declaration_line_is_partial_for_both_callers(self):
        for layout, fixture in self.moved.items():
            with self.subTest(layout=layout):
                index = deepcopy(fixture.index)
                parser = index["staticEvidence"]["javaparser"]
                (site,) = (row for row in parser["calls"] if row["caller"] == fixture.nested_caller)
                (later,) = (row for row in parser["methods"]
                            if all(row[key] == value for key, value in fixture.nested_caller.items()))
                self.assertEqual((site["source"], site["line"]), (later["source"], later["line"]))
                code, original = self.invoke_in_process(canonical(index), fixture.approval, fixture.nested_caller)
                self.assertEqual((code, original["status"], original["reasons"]), (0, "FOUND", []))
                (recorded,) = original["calls"]
                self.assertEqual(recorded["target"], site["target"])
                self.assert_location(recorded["callSite"], (site["source"], site["line"]), "call-site")

                site["caller"] = fixture.nested_empty
                data, approval = self.repin(index, fixture)
                ambiguity = "CALLER_LOCATION_AMBIGUOUS"
                for selected in (fixture.nested_empty, fixture.nested_caller):
                    with self.subTest(selected=selected):
                        self.assert_refusal(self.invoke_in_process(data, fixture.approval, selected),
                                            "MISMATCH", "INDEX_DIGEST_MISMATCH")
                        code, result = self.invoke_in_process(data, approval, selected)
                        self.assertEqual((code, result["status"], result["entry"], result["reasons"],
                                          result["observation"]),
                                         (0, "PARTIAL", selected, [ambiguity], "NOT_COLLECTED"))
                        self.assertEqual(result["provenance"],
                                         dict(original["provenance"], indexSha256=approval["indexSha256"]))
                        if selected == fixture.nested_empty:
                            (call,) = result["calls"]
                            self.assertEqual(call, recorded)
                        else:
                            self.assertEqual(result["calls"], [])
                code, unrelated = self.invoke_in_process(data, approval, fixture.entry)
                self.assertEqual((code, unrelated["status"], unrelated["reasons"],
                                  unrelated["provenance"]["indexSha256"]),
                                 (0, "FOUND", [], approval["indexSha256"]))

    def test_reattributed_call_without_location_cannot_confirm_empty(self):
        for layout, (fixture, _) in self.fixtures.items():
            for position in ("source", "line"):
                with self.subTest(layout=layout, missing=position):
                    self.assert_unlocated_reattribution(fixture, "calls", fixture.entry, position)

    def test_reattributed_call_diagnostic_without_location_cannot_confirm_empty(self):
        for layout, (fixture, _) in self.fixtures.items():
            for field, original in (("unresolved", fixture.deferred), ("excluded", fixture.filtered)):
                for position in ("source", "line"):
                    with self.subTest(layout=layout, field=field, missing=position):
                        self.assert_unlocated_reattribution(fixture, field, original, position)

    def assert_unlocated_reattribution(self, fixture, field, original, position):
        index = deepcopy(fixture.index)
        parser = index["staticEvidence"]["javaparser"]
        (record,) = (row for row in parser[field] if row.get("caller") == original)
        (recipient,) = (row for row in parser["methods"]
                        if all(row[key] == value for key, value in fixture.empty.items()))
        self.assertIs(recipient["hasBody"], True)
        self.assertEqual(record["source"], recipient["source"])
        self.assertLess(record["line"], recipient["line"])
        record["caller"] = fixture.empty
        record.pop(position)
        data, approval = self.repin(index, fixture)
        self.assert_refusal(self.invoke_in_process(data, fixture.approval, original), "MISMATCH", "INDEX_DIGEST_MISMATCH")
        code, result = self.invoke_in_process(data, approval, original)
        self.assertEqual((code, result["status"], result["entry"], result["observation"], result["calls"]),
                         (0, "PARTIAL", original, "NOT_COLLECTED", []))
        self.assertEqual(result["reasons"], ["CALL_SITE_LOCATION_UNAVAILABLE"])
        self.assertEqual(result["provenance"], {
            **self.identity_pins(fixture), "indexSha256": approval["indexSha256"],
            "analyzer": "javaparser", "analyzerVersion": self.versions["javaparser"],
            "adapterVersion": index["provenance"]["adapterVersion"], "configSha256": index["configSha256"],
            "sourceTreeSha256": index["input"]["sourceTreeSha256"],
        })

    def test_javaparser_only_phantom_owner_cannot_hide_calls_or_diagnostics(self):
        for layout, (fixture, _) in self.fixtures.items():
            for field, owner_reason, selected in (
                ("calls", "CALLER_IDENTITY_UNAVAILABLE", fixture.entry),
                ("unresolved", "DIAGNOSTIC_OWNER_UNVERIFIED", fixture.deferred),
                ("excluded", "DIAGNOSTIC_OWNER_UNVERIFIED", fixture.filtered),
            ):
                with self.subTest(layout=layout, field=field):
                    index = deepcopy(fixture.index)
                    parser = index["staticEvidence"]["javaparser"]
                    phantom = dict(fixture.empty, descriptor="(I)V")
                    self.assertNotIn(phantom, index["methods"])
                    owner = next(row for row in parser["methods"]
                                 if all(row[key] == value for key, value in fixture.empty.items()))
                    parser["methods"].append(dict(owner, **phantom))
                    rows = [row for row in parser[field] if row.get("caller") == selected]
                    self.assertTrue(rows)
                    for row in rows:
                        row["caller"] = phantom
                    data, approval = self.repin(index, fixture)
                    code, result = self.invoke_in_process(data, approval, selected)
                    self.assertEqual((code, result["status"], result["observation"], result["calls"]),
                                     (0, "PARTIAL", "NOT_COLLECTED", []))
                    self.assertEqual(result["reasons"], sorted([owner_reason, "INCONSISTENT_METHOD_INVENTORY"]))
                    self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_extra_combined_method_prevents_confirmed_empty(self):
        fixture = self.fixtures["nested"][0]
        index = deepcopy(fixture.index)
        index["methods"].append(dict(fixture.empty, descriptor="(J)V"))
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.empty)
        self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                         (0, "PARTIAL", [], ["INCONSISTENT_METHOD_INVENTORY"]))
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_missing_locations_diagnostics_and_unsupported_shape_do_not_invent_evidence(self):
        fixture = self.fixtures["nested"][0]
        index = deepcopy(fixture.index)
        parser = index["staticEvidence"]["javaparser"]
        for row in parser["methods"]:
            if all(row[field] == value for field, value in fixture.target.items()):
                row.pop("line")
        (site,) = (record for record in parser["calls"] if record["caller"] == fixture.entry)
        site["source"] = "/private/path/never-emit.java"
        parser.pop("unresolved")
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.entry)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertEqual(result["reasons"], ["CALL_DIAGNOSTICS_UNAVAILABLE", "CALL_SITE_LOCATION_UNAVAILABLE",
                                            "TARGET_DECLARATION_UNAVAILABLE"])
        (call,) = result["calls"]
        self.assertEqual(call["declaration"], {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"})
        self.assertNotIn("never-emit", json.dumps(result))
        parser["calls"] = {}
        data, approval = self.repin(index, fixture)
        self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry), "UNSUPPORTED", "INVALID_JAVAPARSER_CALL_EVIDENCE")
        parser.pop("calls")
        data, approval = self.repin(index, fixture)
        self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry), "UNKNOWN", "JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE")

    def test_missing_and_unsupported_javaparser_containers_have_distinct_refusals(self):
        fixture = self.fixtures["flat"][0]
        for field in ("staticEvidence", "javaparser"):
            for shape, status, reason in (("absent", "UNKNOWN", "JAVAPARSER_NOT_PROVIDED"),
                                          ("null", "UNKNOWN", "JAVAPARSER_NOT_PROVIDED"),
                                          ("array", "UNSUPPORTED", "INVALID_JAVAPARSER_EVIDENCE")):
                with self.subTest(field=field, shape=shape):
                    index = deepcopy(fixture.index)
                    container = index if field == "staticEvidence" else index["staticEvidence"]
                    if shape == "absent":
                        del container[field]
                    else:
                        container[field] = [] if shape == "array" else None
                    data, approval = self.repin(index, fixture)
                    self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry), status, reason)
                    self.assert_refusal(self.invoke_in_process(data, fixture.approval, fixture.entry),
                                        "MISMATCH", "INDEX_DIGEST_MISMATCH")

    def test_missing_diagnostic_lists_are_partial_and_wrong_types_are_refused(self):
        for layout, (fixture, _) in self.fixtures.items():
            for field in ("unresolved", "excluded"):
                with self.subTest(layout=layout, field=field):
                    index = deepcopy(fixture.index)
                    parser = index["staticEvidence"]["javaparser"]
                    del parser[field]
                    data, approval = self.repin(index, fixture)
                    code, result = self.invoke_in_process(data, approval, fixture.entry)
                    self.assertEqual((code, result["status"], result["reasons"], result["observation"]),
                                     (0, "PARTIAL", ["CALL_DIAGNOSTICS_UNAVAILABLE"], "NOT_COLLECTED"))
                    self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
                    (call,) = result["calls"]
                    self.assertEqual(call["target"], fixture.target)
                    self.assert_location(call["callSite"], fixture.call_site, "call-site")
                    self.assert_location(call["declaration"], fixture.target_location, "declaration")

                    for invalid in ({"private": "do not emit"}, None):
                        with self.subTest(invalid=invalid):
                            parser[field] = invalid
                            data, approval = self.repin(index, fixture)
                            self.assert_refusal(self.invoke_in_process(data, approval, fixture.entry),
                                                "UNSUPPORTED", "INVALID_JAVAPARSER_CALL_DIAGNOSTICS")

    def test_scope_filtered_declarations_do_not_hide_complete_results(self):
        for layout, reason in (("flat", "excluded-package"), ("nested", "outside-include-package")):
            fixture = self.fixtures[layout][0]
            parser = fixture.analysis["tools"]["javaparser"]
            self.assertIn({"method": fixture.filtered_target, "reason": reason}, parser["excluded"])
            self.assertTrue(any(row.get("caller") == fixture.filtered and row.get("target") == fixture.filtered_target
                                and row["reason"] == reason + "-call" for row in parser["excluded"]))
            self.assertFalse(any(all(row[field] == value for field, value in fixture.filtered_target.items())
                                 for row in parser["methods"]))
            for method, status, targets, reasons in ((fixture.empty, "EMPTY", [], []),
                                                     (fixture.entry, "FOUND", [fixture.target], []),
                                                     (fixture.filtered, "PARTIAL", [], ["EXCLUDED_CALL"])):
                with self.subTest(layout=layout, method=method):
                    code, result = self.invoke_in_process(canonical(fixture.index), fixture.approval, method)
                    self.assertEqual((code, result["status"], result["entry"], result["observation"], result["reasons"]),
                                     (0, status, method, "NOT_COLLECTED", reasons))
                    self.assertEqual([call["target"] for call in result["calls"]], targets)
                    for field, value in self.identity_pins(fixture).items():
                        self.assertEqual(result["provenance"][field], value)

    def test_conflicting_filtered_declaration_stays_partial(self):
        fixture = self.fixtures["flat"][0]
        declaration = {"method": fixture.filtered_target, "reason": "excluded-package"}
        cases = (
            dict(declaration, reason="outside-include-package"),
            dict(declaration, method=fixture.filtered),
            dict(declaration, caller=fixture.filtered_target),
            dict(declaration, target=fixture.target),
        )
        for row in cases:
            with self.subTest(diagnostic=row):
                index = deepcopy(fixture.index)
                diagnostics = index["staticEvidence"]["javaparser"]["excluded"]
                diagnostics[diagnostics.index(declaration)] = row
                data, approval = self.repin(index, fixture)
                code, result = self.invoke_in_process(data, approval, fixture.empty)
                self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                                 (0, "PARTIAL", [], ["DIAGNOSTIC_OWNER_UNVERIFIED"]))
                self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

        index = deepcopy(fixture.index)
        index["staticEvidence"]["javaparser"]["methods"].append(fixture.filtered_target)
        data, approval = self.repin(index, fixture)
        code, result = self.invoke_in_process(data, approval, fixture.empty)
        self.assertEqual((code, result["status"], result["calls"], result["reasons"]),
                         (0, "PARTIAL", [], ["DIAGNOSTIC_OWNER_UNVERIFIED", "INCONSISTENT_METHOD_INVENTORY"]))
        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])

    def test_location_fields_reject_absolute_traversal_and_control_characters(self):
        fixture = self.fixtures["flat"][0]
        for source in ("/private/Runner.java", "generated/../Runner.java", "C:Runner.java", r"src\Runner.java",
                       "generated/Run\tner.java", "generated/Run\x85ner.java", "generated/Run\u202ener.java",
                       "generated[release)/Runner.java", "generated (local/Runner.java", "return.75/Runner.java"):
            with self.subTest(source=source):
                index = deepcopy(fixture.index)
                parser = index["staticEvidence"]["javaparser"]
                call = next(row for row in parser["calls"] if row["caller"] == fixture.entry)
                target = next(row for row in parser["methods"]
                              if all(row[field] == value for field, value in fixture.target.items()))
                call["source"] = target["source"] = source
                data, approval = self.repin(index, fixture)
                code, result = self.invoke(data, approval, fixture.entry)
                self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                                 (0, "PARTIAL", approval["indexSha256"]))
                (edge,) = result["calls"]
                self.assertEqual(edge["callSite"], {"status": "PARTIAL", "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})
                self.assertEqual(edge["declaration"], {"status": "PARTIAL", "reason": "INVALID_DECLARATION_LOCATION"})

    def test_source_text_and_embedded_paths_are_withheld_from_each_location(self):
        for layout, (fixture, _) in self.fixtures.items():
            for source, marker in (("generated/return traceMarker();/private/Runner.java", "traceMarker"),
                                   ("generated/return exampleFunction(42)/Runner.java", "exampleFunction"),
                                   ("generated/return syntheticProbe (42)/Runner.java", "syntheticProbe"),
                                   ("generated/return  syntheticProbe  [42]/Runner.java", "syntheticProbe"),
                                   ("generated/../traversalProbe/Runner.java", "traversalProbe"),
                                   ("generated (/private/pathProbe)/Runner.java", "pathProbe"),
                                   ("generated //private/layoutProbe/Runner.java", "layoutProbe")):
                for affected in (("callSite",), ("declaration",), ("entryDeclaration",),
                                 ("callSite", "declaration", "entryDeclaration")):
                    with self.subTest(layout=layout, affected=affected, marker=marker):
                        index = deepcopy(fixture.index)
                        parser = index["staticEvidence"]["javaparser"]
                        (site,) = (row for row in parser["calls"] if row["caller"] == fixture.entry)
                        entry, target = (next(row for row in parser["methods"]
                                              if all(row[field] == value for field, value in method.items()))
                                         for method in (fixture.entry, fixture.target))
                        for name, row in (("callSite", site), ("declaration", target), ("entryDeclaration", entry)):
                            if name in affected:
                                row["source"] = source
                        data, approval = self.repin(index, fixture)
                        invoke = self.invoke if marker == "traceMarker" else self.invoke_in_process
                        code, result = invoke(data, approval, fixture.entry, withhold=(marker.encode(), b"/private/"))
                        self.assertEqual((code, result["status"], result["observation"]),
                                         (0, "PARTIAL", "NOT_COLLECTED"))
                        self.assertEqual(result["provenance"]["indexSha256"], approval["indexSha256"])
                        (edge,) = result["calls"]
                        self.assertEqual(edge["target"], fixture.target)
                        declaration = {"status": "PARTIAL", "reason": "INVALID_DECLARATION_LOCATION"}
                        reasons = set()
                        if "callSite" in affected or "entryDeclaration" in affected:
                            reasons.add("CALL_SITE_LOCATION_UNAVAILABLE")
                            self.assertEqual(edge["callSite"], {"status": "PARTIAL",
                                                                "reason": "CALL_SITE_LOCATION_UNAVAILABLE"})
                        else:
                            self.assert_location(edge["callSite"], fixture.call_site, "call-site")
                        if "declaration" in affected:
                            # This target also owns a call whose source can no longer be verified.
                            self.assertTrue(any(row["caller"] == fixture.target for row in parser["calls"]))
                            reasons.update({"CALL_SITE_LOCATION_UNAVAILABLE", "TARGET_DECLARATION_UNAVAILABLE"})
                            self.assertEqual(edge["declaration"], declaration)
                        else:
                            self.assert_location(edge["declaration"], fixture.target_location, "declaration")
                        if "entryDeclaration" in affected:
                            reasons.add("ENTRY_DECLARATION_UNAVAILABLE")
                            self.assertEqual(result["entryDeclaration"], declaration)
                        else:
                            self.assert_location(result["entryDeclaration"], (entry["source"], entry["line"]), "declaration")
                        self.assertEqual(result["reasons"], sorted(reasons))

    def test_consistently_rewritten_locations_cannot_replace_manifest_paths(self):
        fixture = self.fixtures["flat"][0]
        index = deepcopy(fixture.index)
        original = fixture.call_site[0]
        fragment = "generated/return sourceFragment (42)/Relay.java"
        parser = index["staticEvidence"]["javaparser"]
        for field in ("calls", "methods", "unresolved", "excluded"):
            for row in parser[field]:
                if row.get("source") == original:
                    row["source"] = fragment
        listed = index["input"]["sourceFiles"]
        for files in (listed, [dict(row, path=fragment) if row["path"] == original else row
                               for row in listed]):
            with self.subTest(source_files=files):
                index["input"]["sourceFiles"] = files
                data, approval = self.repin(index, fixture)
                code, result = self.invoke(data, approval, fixture.entry, withhold=(b"sourceFragment",))
                self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                                 (0, "PARTIAL", approval["indexSha256"]))
                self.assertIn("CALL_SITE_LOCATION_UNAVAILABLE", result["reasons"])
                (edge,) = result["calls"]
                self.assertEqual(edge["target"], fixture.target)
                for location in (result["entryDeclaration"], edge["callSite"], edge["declaration"]):
                    self.assertEqual(set(location), {"status", "reason"})

    def test_location_fields_are_bound_by_the_independent_index_digest(self):
        fixture = self.fixtures["nested"][0]
        index = deepcopy(fixture.index)
        parser = index["staticEvidence"]["javaparser"]
        (call,) = (row for row in parser["calls"] if row["caller"] == fixture.entry)
        call["source"] = "other[release]/Runner.java"
        target = next(row for row in parser["methods"] if all(row[key] == value for key, value in fixture.target.items()))
        target["line"] += 1
        self.assert_refusal(self.invoke(canonical(index), fixture.approval, fixture.entry),
                            "UNKNOWN", "INVALID_METHOD_INDEX")
        data, _ = self.repin(index, fixture)
        self.assert_refusal(self.invoke(data, fixture.approval, fixture.entry), "MISMATCH", "INDEX_DIGEST_MISMATCH")

    def test_stdin_only_strict_json_and_byte_limit(self):
        fixture = self.fixtures["flat"][0]
        allowed, entry = fixture.approval, fixture.entry
        data = canonical(fixture.index)
        for payload, status, reason in (
            (b"", "UNKNOWN", "INDEX_NOT_PROVIDED"),
            (canonical(str(fixture.artifact)), "UNSUPPORTED", "EXPECTED_METHOD_INDEX_V1"),
            (canonical(fixture.analysis), "UNSUPPORTED", "EXPECTED_METHOD_INDEX_V1"),
            (data + b" {}", "UNSUPPORTED", "INVALID_INDEX_JSON"),
            (b'{"schema":"unknown",' + data[1:], "UNSUPPORTED", "INVALID_INDEX_JSON"),
            (b"\xff", "UNSUPPORTED", "INVALID_INDEX_JSON"),
            (b" " * (MAX_BYTES + 1), "UNSUPPORTED", "INDEX_BYTE_LIMIT"),
        ):
            self.assert_refusal(self.invoke(payload, allowed, entry), status, reason)
        self.assert_refusal(self.invoke(data, allowed, entry, "--index", str(fixture.artifact)),
                            "UNSUPPORTED", "INVALID_ARGUMENTS")
        self.assert_refusal(self.invoke(data, None, entry), "UNKNOWN", "INDEX_APPROVAL_NOT_PROVIDED")
        code, exact_limit = self.invoke(data.ljust(MAX_BYTES), allowed, entry)
        self.assertEqual((code, exact_limit["status"], exact_limit["provenance"]["indexSha256"]),
                         (0, "FOUND", allowed["indexSha256"]))

    def test_documented_invocations_leave_cold_caches_unwritten(self):
        fixture, replacement = self.fixtures["flat"]
        data = canonical(fixture.index)
        with TemporaryDirectory(prefix="static-call-map-writable-") as temporary:
            workspace = Path(temporary)
            consumer, cache = workspace / "consumer", workspace / "cache"
            self.copy_product(consumer)
            cache.mkdir()
            self.assertTrue(os.access(consumer / "jjamtong/tools/method_evidence", os.W_OK))
            self.assertTrue(os.access(cache, os.W_OK))
            before = self.snapshot(workspace)
            for bytecode in ("environment", "flag", "launcher"):
                for cache_prefix in (None, cache):
                    with self.subTest(bytecode=bytecode, cache_prefix=cache_prefix is not None):
                        options = {"consumer": consumer, "cache": cache_prefix, "bytecode": bytecode}
                        code, result = self.invoke(data, fixture.approval, fixture.entry, **options)
                        self.assertEqual((code, result["status"], result["provenance"]["indexSha256"]),
                                         (0, "FOUND", fixture.approval["indexSha256"]))
                        self.assertEqual(self.snapshot(workspace), before)
                        denied = self.invoke(canonical(replacement.index), fixture.approval, fixture.entry, **options)
                        self.assert_refusal(denied, "MISMATCH", "BUILD_IDENTITY_MISMATCH")
                        self.assertEqual(self.snapshot(workspace), before)
                        self.assert_refusal(self.invoke(data, None, fixture.entry, **options),
                                            "UNKNOWN", "INDEX_APPROVAL_NOT_PROVIDED")
                        self.assertEqual(self.snapshot(workspace), before)

    def test_launcher_on_cold_read_only_checkout_with_writable_cache(self):
        self.assertFalse((self.consumer / "experiments").exists())
        self.assertFalse(os.access(self.consumer / "jjamtong/tools/method_evidence", os.W_OK))
        self.assertFalse(any(path.name == "__pycache__" for path in self.before))
        with TemporaryDirectory(prefix="static-call-map-cache-") as temporary:
            cache = Path(temporary)
            self.assertTrue(os.access(cache, os.W_OK))
            for layout, (fixture, replacement) in self.fixtures.items():
                with self.subTest(layout=layout):
                    options = {"cache": cache, "bytecode": "launcher"}
                    code, result = self.invoke(canonical(fixture.index), fixture.approval, fixture.entry, **options)
                    self.assertEqual((code, result["status"], result["observation"]), (0, "FOUND", "NOT_COLLECTED"))
                    self.assertEqual({field: result["provenance"][field] for field in fixture.approval}, fixture.approval)
                    (call,) = result["calls"]
                    self.assertEqual(call["target"], fixture.target)
                    self.assert_location(call["callSite"], fixture.call_site, "call-site")
                    self.assert_location(call["declaration"], fixture.target_location, "declaration")
                    self.assertEqual(self.snapshot(self.consumer), self.before)
                    self.assertEqual(self.snapshot(cache), {})
                    denied = self.invoke(canonical(replacement.index), fixture.approval, fixture.entry, **options)
                    self.assert_refusal(denied, "MISMATCH", "BUILD_IDENTITY_MISMATCH")
                    self.assertEqual(self.snapshot(self.consumer), self.before)
                    self.assertEqual(self.snapshot(cache), {})
                    self.assert_refusal(self.invoke(canonical(fixture.index), None, fixture.entry, **options),
                                        "UNKNOWN", "INDEX_APPROVAL_NOT_PROVIDED")
                    self.assertEqual(self.snapshot(self.consumer), self.before)
                    self.assertEqual(self.snapshot(cache), {})


if __name__ == "__main__":
    unittest.main()
