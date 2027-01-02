"""Offline #85 acceptance using fresh JARs and the existing evidence consumers."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from experiments.jpa_context.replay import replay
from jjamtong.tools.method_evidence.evidence import _diagnostic_pages, _publish_source_locations, create_index, save_index
from jjamtong.tools.service_analysis.workspace import SourceWorkspace
from tests.test_call_path_view_browser import chrome_binary
from tests.test_static_call_paths import MODULE, OfflineJava, ROOT, dependencies, java_home, method


LAYOUTS = {"generated": "src/main/java", "inherited": "components/catalogue/java"}
APPLICATION = method("archive.ArchiveApplication", "main", "([Ljava/lang/String;)V")
GET_ID = method("archive.Shelf", "getId", "()Ljava/lang/Long;")
GET_SECTION = method("archive.Shelf", "getSection", "()Ljava/lang/String;")
BASE_GET_ID = method("catalog.key.RecordKey", "getId", GET_ID["descriptor"])
PRIVATE = method("archive.Lookup", "matches", "(Ljava/lang/Long;Ljava/lang/Long;)Z")
SAME_ID = method("archive.Lookup", "sameId", "(Larchive/Shelf;Larchive/Shelf;)Z")
BY_ID = method("archive.Lookup", "byId", "(J)Ljava/util/Optional;")
BY_SECTION = method("archive.Lookup", "bySection", "(Ljava/lang/String;)Ljava/util/Optional;")
DECLARED = method("archive.ShelfStore", "findBySection", BY_SECTION["descriptor"])
INHERITED = method("org.springframework.data.repository.CrudRepository", "findById",
                   "(Ljava/lang/Object;)Ljava/util/Optional;")


def required_browser():
    return os.environ.get("JJAMTONG_REQUIRE_GENERATED_BROWSER") == "1"


def command(module, *args, data=None):
    return subprocess.run(
        [sys.executable, "-B", "-m", module, *map(str, args)], cwd=ROOT,
        input=data, capture_output=True, text=True, encoding="utf-8", timeout=15,
    )


@contextmanager
def serve_sources(current, baseline):
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        [sys.executable, "-B", "-m", "jjamtong.tools.service_analysis",
         "--snapshot", str(current), "--baseline", str(baseline), "--port", "0"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=errors,
    ) as server:
        try:
            ready, _, _ = select.select([server.stdout], [], [], 8)
            line = os.read(server.stdout.fileno(), 512).decode().strip() if ready else ""
            address = re.fullmatch(r"Source analysis: (http://127\.0\.0\.1:[0-9]+/service-analysis)", line)
            if not address:
                errors.seek(0)
                raise AssertionError(f"Source viewer startup failed: {errors.read(3000).decode()}")
            yield address[1]
        finally:
            server.terminate()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=3)


class GeneratedMethodConsumer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home, analyzer = java_home(), dependencies()
        if not (home and analyzer and os.environ.get("LOMBOK_JAR")):
            message = "Requires JDK 21, pinned offline analyzer JARs and LOMBOK_JAR"
            if required_browser():
                raise AssertionError(message)
            raise unittest.SkipTest(message)
        directory = tempfile.TemporaryDirectory(prefix="generated-consumer-")
        cls.addClassCleanup(directory.cleanup)
        cls.root = root = Path(directory.name).resolve()
        cls.store = root / "indexes"
        started = time.monotonic()
        java = OfflineJava(home, root, analyzer[0])
        jars, lombok, digests = replay.stage_dependencies(root / "lib", consumer=True)
        jdk = home / "bin"
        inputs = {"schemaVersion": 1, "repository": "DDINGJOO/JJAM-TONG",
                  "java": java.properties["java.version"], "dependencies": digests}
        java.run("javac", "-J-Xmx256m", "-proc:none", "-cp", java.cp,
                 "-d", root / "analyzer-classes",
                 ROOT / "jjamtong/tools/service_analysis/SourceIndex.java")
        cls.variants = {}
        for variant, layout in LAYOUTS.items():
            # Each build and its analysis get the same budget regardless of fixture order.
            java.deadline = time.monotonic() + replay.TIMEOUT
            work = root / variant
            source = work / layout
            artifact = work / "fixture.jar"
            runtime = replay.replay(work, jdk, jars, lombok, inputs, variant, consumer_root=layout)
            identity = {"repository": "https://github.com/DDINGJOO/JJAM-TONG",
                        "revision": runtime["identity"]["sourceSha256"],
                        "build": runtime["identity"]["buildSha256"], "module": MODULE,
                        "artifactSha256": runtime["runtimeArtifactSha256"]}
            manifest = dict(identity, sourceState="clean", sourceFiles=[
                {"path": path, "sha256": digest} for path, digest in runtime["sourceFiles"].items()
            ])
            meta_file, analysis_file = work / "manifest.json", work / "analysis.json"
            meta_file.write_text(json.dumps(manifest), encoding="utf-8")
            java.run("java", "-XX:ActiveProcessorCount=2", "-XX:+UseSerialGC", "-Xmx768m",
                     f"-Djava.io.tmpdir={work}", "-cp", java.cp, "io.jjamtong.analysis.Main",
                     "--source-root", source, "--artifact", artifact, "--metadata", meta_file,
                     "--module", MODULE, "--include-package", "archive",
                     "--exclude-package", "archive.internal", "--artifact-format", "spring-boot",
                     "--entrypoint-policy", "all-included-methods", "--output", analysis_file)
            analysis = json.loads(analysis_file.read_bytes())
            index = create_index(analysis, manifest, artifact, source, variant, include_source_files=True,
                                 approved_source_paths=sorted(runtime["sourceFiles"]))
            publication = save_index(index, cls.store)
            approval = {"buildIdentity": identity, "analysisRunId": variant, "indexSha256": index["indexSha256"]}
            snapshot = work / "snapshot.json"
            source_layout = {"schema": "jjamtong.source-layout.v1",
                             "modules": [{"id": MODULE, "sourceRoots": [layout]}]}
            source_jars = [str(jar) for jar in jars if jar.name.startswith(("spring-boot-", "spring-data-commons-"))]
            java.run("java", "-XX:ActiveProcessorCount=2", "-Xmx256m", f"-Djava.io.tmpdir={work}",
                     "-cp", java.cp, "SourceIndex", "--source", work, "--output", snapshot,
                     "--label", variant, "--module-layout-json", json.dumps(source_layout),
                     "--classpath-json", json.dumps(source_jars), "--max-output-bytes", "1048576")
            cls.variants[variant] = {"source": source, "artifact": artifact, "runtime": runtime,
                                     "manifest": manifest, "analysis": analysis, "index": index,
                                     "publication": publication, "approval": approval, "snapshot": snapshot}
        cls.producer_seconds = round(time.monotonic() - started, 2)
        cls.workspace = SourceWorkspace(cls.variants["generated"]["snapshot"], cls.variants["inherited"]["snapshot"])

    def declaration(self, variant, key):
        result = command("jjamtong.tools.method_evidence", "declaration", "--store", self.store,
                         "--run-id", variant, "--module", key["module"], "--class-name", key["class"],
                         "--name", key["name"], "--descriptor", key["descriptor"])
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        value = json.loads(result.stdout)
        self.assertEqual(value["method"], list(key.values()))
        self.assertEqual(value["buildIdentity"], self.variants[variant]["approval"]["buildIdentity"])
        return value

    def call_map(self, variant, key, approval):
        args = ("--approval", json.dumps(approval)) if approval is not None else ()
        result = command("jjamtong.tools.method_evidence.static_call_map", *args, "--method", *key.values(),
                         data=self.variants[variant]["publication"].read_text(encoding="utf-8"))
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def test_terminal_uses_persisted_real_declarations_and_runtime_stays_distinct(self):
        results = {}
        for variant, data in self.variants.items():
            with self.subTest(variant=variant):
                generated = variant == "generated"
                runtime = data["runtime"]
                self.assertEqual(runtime["getIdWithoutProcessor"], not generated)
                index = data["index"]
                self.assertEqual(index["input"]["artifactSha256"], runtime["runtimeArtifactSha256"])
                getter = self.declaration(variant, GET_ID)
                self.assertEqual((getter["status"], getter["javaparser"], getter["wala"]),
                                 ("PARTIAL", "NOT_INDEXED", "WITH_BODY") if generated
                                 else ("MATCHED", "WITH_BODY", "WITH_BODY"))
                for key in (APPLICATION, GET_SECTION, PRIVATE, DECLARED):
                    value = self.declaration(variant, key)
                    kind = "ABSTRACT" if key == DECLARED else "WITH_BODY"
                    self.assertEqual((value["status"], value["javaparser"], value["wala"]),
                                     ("MATCHED", kind, kind))
                self.assertEqual(self.declaration(variant, INHERITED)["status"], "UNRESOLVED")

                same_id = self.declaration(variant, SAME_ID)
                unresolved = same_id["callDiagnostics"]["javaparser"]["unresolved"]
                sites = [site for site in runtime["callSites"] if site["caller"] == "archive.Lookup#sameId/2"]
                self.assertEqual(len(sites), 2)
                self.assertEqual(len({site["line"] for site in sites}), 1)
                # The JDK probe locates the receiver. JavaParser and the viewer locate the method name.
                positions = sorted((site["line"], site["column"] + site["select"].rindex(".") + 1)
                                   for site in sites)
                # The outer invocation also depends on the two unresolved argument types.
                line = positions[0][0]
                source = (replay.HERE / "shared/archive/Lookup.java").read_text(encoding="utf-8")
                outer = (line, source.splitlines()[line - 1].index("matches(") + 1)
                expected = sorted([outer, *positions]) if generated else []
                self.assertEqual(unresolved["count"], len(expected))
                self.assertEqual(sorted((site["line"], site["column"]) for site in unresolved["sites"]),
                                 expected)
                self.assertTrue(all(site["reason"] == "call-resolution-failed" and "target" not in site
                                    for site in unresolved["sites"]))
                parser, wala = (index["staticEvidence"][name] for name in ("javaparser", "wala"))
                raw = [row for row in data["analysis"]["tools"]["javaparser"]["unresolved"]
                       if row.get("caller") == SAME_ID]
                self.assertEqual([row for row in parser["unresolved"] if row.get("caller") == SAME_ID], raw)
                self.assertTrue(all(row["source"] == "archive/Lookup.java" and row["failureType"] for row in raw))
                self.assertEqual(sum(call["caller"] == SAME_ID and call["target"] == GET_ID
                                     for call in wala["calls"]), 2)
                self.assertEqual(sorted((call["line"], call["column"]) for call in parser["calls"]
                                        if call["caller"] == SAME_ID and call["target"] == GET_ID),
                                 [] if generated else positions)

                declared = self.declaration(variant, BY_SECTION)
                inherited = self.declaration(variant, BY_ID)
                unresolved_declared, = declared["callDiagnostics"]["wala"]["unresolved"]["sites"]
                self.assertEqual((unresolved_declared["target"], unresolved_declared["reason"]),
                                 (list(DECLARED.values()), "no-included-CHA-target"))
                unresolved_inherited, = inherited["callDiagnostics"]["wala"]["unresolved"]["sites"]
                self.assertEqual((unresolved_inherited["target"][1:3], unresolved_inherited["reason"]),
                                 (["archive.ShelfStore", "findById"], "no-included-CHA-target"))
                self.assertEqual(inherited["callDiagnostics"]["javaparser"]["excluded"]["sites"][0]["target"],
                                 list(INHERITED.values()))
                self.assertFalse(any(call["caller"] in (BY_SECTION, BY_ID) for call in wala["calls"]
                                     if call["target"]["name"] in ("findBySection", "findById")))
                self.assertEqual(len(runtime["repositoryProxies"]), 2)
                self.assertEqual(sum(phase["jdbcCompletedReads"] for phase in runtime["phases"].values()), 4)
                self.assertEqual(runtime["phases"]["repeat"]["jdbcCompletedReads"], 0)
                self.assertEqual(runtime["phases"]["declared"]["jdbcCompletedReads"], 1)
                results[variant] = {"artifact": runtime["runtimeArtifactSha256"], "getter": getter["status"],
                                    "terminalUnresolvedRows": unresolved["count"],
                                    "runtimeProbeSourceSites": sum(site["sourceStatus"] == "UNRESOLVED" for site in sites),
                                    "completedReads": 4}
        print("Generated method terminal evidence " + json.dumps(results, sort_keys=True))

    def test_wrong_build_and_missing_approval_are_rejected(self):
        for variant, other in (("generated", "inherited"), ("inherited", "generated")):
            with self.subTest(variant=variant):
                current, wrong = self.variants[variant], self.variants[other]
                self.assertNotEqual(current["manifest"]["artifactSha256"], wrong["manifest"]["artifactSha256"])
                for artifact, source, reason in (
                    (wrong["artifact"], current["source"], "Artifact bytes mismatch"),
                    (current["artifact"], wrong["source"], "Analysis source bytes mismatch"),
                ):
                    with self.assertRaisesRegex(ValueError, reason):
                        create_index(current["analysis"], current["manifest"], artifact, source, "wrong-input")
                legacy = {key: value for key, value in current["manifest"].items()
                          if key != "artifactSha256"}
                with self.assertRaisesRegex(ValueError, "Missing or invalid build field: artifactSha256"):
                    create_index(current["analysis"], legacy, current["artifact"], current["source"], "legacy")
                status, match = self.call_map(variant, BY_SECTION, current["approval"])
                self.assertEqual((status, match["status"]), (0, "FOUND"))
                self.assertEqual([call["target"] for call in match["calls"]], [DECLARED])
                status, mismatch = self.call_map(variant, BY_SECTION, wrong["approval"])
                self.assertEqual((status, mismatch["status"], mismatch["reason"]),
                                 (2, "MISMATCH", "BUILD_IDENTITY_MISMATCH"))
                self.assertNotIn("calls", mismatch)
                status, unknown = self.call_map(variant, BY_SECTION, None)
                self.assertEqual((status, unknown["status"]), (2, "UNKNOWN"))
                self.assertNotIn("calls", unknown)
        print("Generated method build checks: exact FOUND, crossed MISMATCH, missing approval UNKNOWN")

    def test_source_views_keep_originals_and_versioned_call_locations(self):
        for variant, version in (("generated", "current"), ("inherited", "baseline")):
            with self.subTest(variant=variant):
                scope = {"version": version, "module": MODULE}
                applications = self.workspace.applications(scope)
                self.assertEqual([(item["className"], item["status"]) for item in applications["items"]],
                                 [(APPLICATION["class"], "CANDIDATE")])
                app, = applications["items"]
                self.assertEqual(app["path"], f"{LAYOUTS[variant]}/archive/ArchiveApplication.java")
                full = self.workspace.methods(dict(scope, focus="all", include_private="true"))["items"]
                focused = self.workspace.methods(dict(scope, focus="connected", include_private="false"))["items"]
                original = {(row["className"], row["name"]): row for row in full}
                shown = {(row["className"], row["name"]) for row in focused}
                getters = (GET_SECTION,) if version == "current" else (GET_SECTION, GET_ID, BASE_GET_ID)
                for key in (*getters, PRIVATE):
                    pair = key["class"], key["name"]
                    self.assertIn(pair, original)
                    self.assertNotIn(pair, shown)
                snapshot = json.loads(self.variants[variant]["snapshot"].read_bytes())
                retained = {row["id"]: row for row in snapshot["methods"]}
                for key in getters:
                    accessor = original[key["class"], key["name"]]
                    self.assertGreater(accessor["incoming"], 0)
                    self.assertIn("simple-accessor", retained[accessor["id"]]["noiseReasons"])
                private_id = original[PRIVATE["class"], PRIVATE["name"]]["id"]
                self.assertEqual(retained[private_id]["visibility"], "private")
                self.assertEqual((GET_ID["class"], GET_ID["name"]) in original, variant == "inherited")
                same_id = original[SAME_ID["class"], SAME_ID["name"]]
                graph = self.workspace.graph({"version": version, "method_id": same_id["id"]})
                sites = [site for site in graph["boundaries"] if ".getId(" in site["expression"]]
                self.assertEqual(len(sites), 2 if variant == "generated" else 0)
                self.assertEqual(len({site["id"] for site in sites}), len(sites))
                self.assertTrue(all(site["resolution"] == "UNRESOLVED" and "declaredTarget" not in site
                                    for site in sites))
                graph_methods = {(row["className"], row["name"]) for row in graph["methods"]}
                if variant == "inherited":
                    self.assertIn((GET_ID["class"], GET_ID["name"]), graph_methods)
                    self.assertIn(("catalog.key.RecordKey", "getId"), graph_methods)
                    self.assertIn((PRIVATE["class"], PRIVATE["name"]), graph_methods)
                    search = dict(scope, q="getId")
                    connected = self.workspace.methods(dict(search, focus="connected"))
                    self.assertEqual((connected["matchStatus"], connected["hiddenCount"], connected["items"]),
                                     ("FILTERED_OUT", 2, []))
                    matches = self.workspace.methods(dict(search, focus="all"))["items"]
                    self.assertEqual({(row["className"], row["name"]) for row in matches},
                                     {(key["class"], key["name"]) for key in (GET_ID, BASE_GET_ID)})
                else:
                    self.assertNotIn((GET_ID["class"], GET_ID["name"]), graph_methods)
                inherited = original[BY_ID["class"], BY_ID["name"]]
                boundary, = self.workspace.method({"version": version, "id": inherited["id"]})["calls"]
                self.assertEqual(boundary["resolution"], "EXTERNAL_DECLARATION")
                self.assertIn(INHERITED["class"] + "#" + INHERITED["name"], boundary["declaredTarget"])

    def test_keyboard_in_real_browser_at_both_widths(self):
        if not required_browser():
            self.skipTest("Set JJAMTONG_REQUIRE_GENERATED_BROWSER=1 for host Chrome replay")
        chrome, node = chrome_binary(), shutil.which("node")
        self.assertTrue(chrome and node, "An installed Chrome and Node are required for keyboard replay")
        driver = replay.HERE / "consumer_browser.cjs"
        current, baseline = (self.variants[name]["snapshot"] for name in LAYOUTS)
        with serve_sources(current, baseline) as url:
            config = {"chrome": chrome, "url": url, "profile": str(self.root / "chrome")}
            with subprocess.Popen(
                [node, driver], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, start_new_session=True,
            ) as browser:
                try:
                    output, error = browser.communicate(json.dumps(config).encode(), timeout=50)
                except subprocess.TimeoutExpired:
                    os.killpg(browser.pid, signal.SIGKILL)
                    browser.communicate(timeout=5)
                    self.fail("Chrome replay exceeded 50 seconds")
            self.assertEqual(browser.returncode, 0, error.decode(errors="replace"))
            result = json.loads(output)
            self.assertEqual([row["width"] for row in result], [390, 1280])
            self.assertEqual([row["connectedGetterSearchHidden"] for row in result], [2, 2])
            self.assertTrue(all(row["connectedCallGraph"] for row in result))
            print("Generated method browser evidence " + json.dumps(result, ensure_ascii=False))

    @classmethod
    def tearDownClass(cls):
        print(f"Generated method producer: {cls.producer_seconds:.2f}s for two local builds and both analyzers")


class SourceLocationPublication(unittest.TestCase):
    def test_optional_column_keeps_v1_locations_and_respects_path_screening(self):
        key = tuple(SAME_ID.values())
        legacy = dict(caller=SAME_ID, reason="call-resolution-failed", source="archive/Lookup.java", line=31)
        positioned = dict(legacy, column=16)
        hidden = dict(positioned, source="hidden/Lookup.java")
        parser = {"unresolved": [legacy, positioned, hidden]}
        published = _publish_source_locations(parser, {legacy["source"]}, {hidden["source"]: 1})
        self.assertEqual(published["unresolved"][2], {"caller": SAME_ID, "reason": hidden["reason"], "sourceGroup": 1})
        self.assertEqual(parser["unresolved"][2], dict(positioned, source="hidden/Lookup.java"))
        page = _diagnostic_pages(published["unresolved"], key, 0)["reported"]
        self.assertEqual(page["count"], 3)
        self.assertEqual(page["sites"], [{"reason": legacy["reason"], "line": 31},
                                         {"reason": legacy["reason"], "line": 31, "column": 16},
                                         {"reason": legacy["reason"]}])
        for invalid in (dict(legacy, column=0), dict(legacy, column=True), dict(positioned, line=-1)):
            self.assertIsNone(_diagnostic_pages([invalid], key, 0))


class StructuralSourceConsumer(unittest.TestCase):
    def test_accessor_binding_and_chained_sites_in_an_unrelated_plain_java_layout(self):
        home, analyzer = java_home(), dependencies()
        if not (home and analyzer):
            self.skipTest("Requires JDK 21 and pinned offline analyzer JARs")
        with tempfile.TemporaryDirectory(prefix="source-structure-") as directory:
            root = Path(directory).resolve()
            java = OfflineJava(home, root, analyzer[0])
            layout = "domain/units"
            source = root / layout / "quotation/Quote.java"
            source.parent.mkdir(parents=True)
            source.write_text("""package quotation;
public class Quote extends MiddleQuote {
    @Override public Quote getBand() { return super.getBand(); }
    @Override public Quote getAdjusted() { return super.getAdjusted(); }
    public Quote getQualified() { return ((this.band)); }
    public Quote getBand(Quote request) { return band; }
    public Quote getParameter(Quote band) { return band; }
    public Quote getLocal() { Quote band = this.band; return band; }
    public void setBand(Quote replacement) { this.band = (replacement); }
    public void setBare(Quote replacement) { band = replacement; }
    public void setComputed(Quote replacement) { this.band = replacement.repeat(); }
    public void setComputedReceiver(Quote replacement) { repeat().band = replacement; }
    public void setNonField(Quote replacement) { replacement = this.band; }
    public void setCompound(int increment) { this.count += increment; }
    private Quote repeat() { return this; }
    public Quote estimate() {
        Quote quote = repeat().repeat();
        quote.setBand(quote);
        quote.setBare(quote);
        quote.setComputed(quote);
        quote.setComputedReceiver(quote);
        quote.setNonField(quote);
        quote.setCompound(1);
        return quote.getBand().getQualified().getBand(quote).getParameter(quote).getLocal().getAdjusted();
    }
    public static void main(String[] args) { new Quote().estimate(); }
}
class MiddleQuote extends QuoteBase {
    @Override public Quote getBand() { return (super.getBand()); }
}
class QuoteBase {
    protected Quote band;
    protected int count;
    public Quote getBand() { return ((this.band)); }
    public Quote getAdjusted() { return refresh().band; }
    private Quote refresh() { return new Quote(); }
}
""", encoding="utf-8")
            draft = "draft/units"
            unresolved_source = root / draft / "quotation/DraftQuote.java"
            unresolved_source.parent.mkdir(parents=True)
            unresolved_source.write_text("""package quotation;
class DraftQuote extends QuoteBase {
    public Quote getDraft() { return super.getDraft(); }
    public Quote preview() { return getDraft(); }
}
""", encoding="utf-8")
            classes = root / "analyzer-classes"
            java.run("javac", "-proc:none", "-cp", java.cp, "-d", classes,
                     ROOT / "jjamtong/tools/service_analysis/SourceIndex.java")
            snapshot = root / "source.json"
            module_layout = {"schema": "jjamtong.source-layout.v1",
                             "modules": [{"id": MODULE, "sourceRoots": [layout, draft]}]}
            java.run("java", "-cp", java.cp, "SourceIndex", "--source", root, "--output", snapshot,
                     "--label", "quotation", "--module-layout-json", json.dumps(module_layout))
            workspace = SourceWorkspace(snapshot)
            accessors = {("quotation.Quote", "getBand", "()"), ("quotation.Quote", "getQualified", "()"),
                         ("quotation.MiddleQuote", "getBand", "()"), ("quotation.QuoteBase", "getBand", "()"),
                         ("quotation.Quote", "setBand", "(quotation.Quote)"),
                         ("quotation.Quote", "setBare", "(quotation.Quote)")}
            controls = {("quotation.Quote", "getBand", "(quotation.Quote)"), ("quotation.Quote", "getLocal", "()"),
                        ("quotation.Quote", "getParameter", "(quotation.Quote)"),
                        ("quotation.Quote", "getAdjusted", "()"), ("quotation.QuoteBase", "getAdjusted", "()"),
                        ("quotation.DraftQuote", "getDraft", "()"),
                        ("quotation.Quote", "setComputed", "(quotation.Quote)"),
                        ("quotation.Quote", "setComputedReceiver", "(quotation.Quote)"),
                        ("quotation.Quote", "setNonField", "(quotation.Quote)"),
                        ("quotation.Quote", "setCompound", "(int)")}

            def method_key(row):
                return row["className"], row["name"], row["signature"]

            full = {method_key(row): row for row in workspace.methods({"focus": "all"})["items"]}
            focused = {method_key(row) for row in workspace.methods({"focus": "connected"})["items"]}
            graph = workspace.graph({"method_id": full["quotation.Quote", "estimate", "()"]["id"]})
            graph_methods = {method_key(row) for row in graph["methods"]}
            draft_key = ("quotation.DraftQuote", "getDraft", "()")
            for key in accessors | controls:
                with self.subTest(method=key):
                    self.assertGreater(full[key]["incoming"], 0)
                    self.assertEqual("simple-accessor" in full[key]["noiseReasons"], key in accessors)
                    self.assertEqual(key in focused, key in controls)
                    if key != draft_key:
                        self.assertIn(key, graph_methods)
            repeat_id = full["quotation.Quote", "repeat", "()"]["id"]
            for setter in ("setComputed", "setComputedReceiver"):
                self.assertIn((full["quotation.Quote", setter, "(quotation.Quote)"]["id"], repeat_id),
                              {(edge["source"], edge["target"]) for edge in graph["edges"]})
            for owner, base in (("quotation.Quote", "quotation.MiddleQuote"),
                                ("quotation.MiddleQuote", "quotation.QuoteBase")):
                delegate_call, = workspace.method({"id": full[owner, "getBand", "()"]["id"]})["calls"]
                self.assertEqual(delegate_call["resolution"], "SOURCE_DECLARATION")
                self.assertEqual(delegate_call["target"], full[base, "getBand", "()"]["id"])
            draft_call, = workspace.method({"id": full[draft_key]["id"]})["calls"]
            self.assertEqual(draft_call["resolution"], "UNRESOLVED")
            draft_graph = workspace.graph({"method_id": full["quotation.DraftQuote", "preview", "()"]["id"]})
            self.assertIn(draft_key, {method_key(row) for row in draft_graph["methods"]})
            self.assertIn(draft_call, draft_graph["boundaries"])

            target_classes = root / "classes"
            artifact, metadata, analysis = (root / name for name in ("quotation.jar", "build.json", "analysis.json"))
            metadata.write_text("{}", encoding="utf-8")
            java.run("javac", "-proc:none", "--release", "17", "-d", target_classes, source)
            java.run("jar", "--create", "--file", artifact, "-C", target_classes, ".")
            java.run("java", "-XX:ActiveProcessorCount=2", "-Xmx512m", f"-Djava.io.tmpdir={root}",
                     "-cp", java.cp, "io.jjamtong.analysis.Main", "--source-root", root / layout,
                     "--artifact", artifact, "--module", MODULE, "--metadata", metadata, "--output", analysis,
                     "--include-package", "quotation", "--entrypoint", "quotation.Quote")
            calls = json.loads(analysis.read_bytes())["tools"]["javaparser"]["calls"]
            lines = source.read_text(encoding="utf-8").splitlines()
            expected = [(line, match.start() + 1) for line, text in enumerate(lines, 1)
                        if "quote = " in text for match in re.finditer(r"repeat\(", text)]
            self.assertEqual(len(expected), 2)
            self.assertEqual(sorted((call["line"], call["column"]) for call in calls
                                    if call["caller"]["name"] == "estimate" and call["target"]["name"] == "repeat"),
                             expected)
