"""Independent source-to-UI expectations; the target application is never run."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from .workspace import SourceWorkspace

REPO = Path(__file__).resolve().parents[3]
JAVA_HOME = Path(os.environ.get("JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"))


class LegacyPositionContractTests(unittest.TestCase):
    def test_legacy_snapshot_preserves_uncollected_lines_and_omitted_guard_position(self):
        path = "generated sources/src/main/java/report/Summary.java"
        condition = {"kind": "if", "expression": "available", "branch": "then"}
        method = {"id": "old-method", "className": "report.Summary", "name": "build",
                  "signature": "()", "path": path, "line": 0, "kind": "method"}
        call = {"id": "old-method:call:0:0", "source": "old-method", "target": "old-method",
                "path": path, "line": 0, "resolution": "SOURCE_DECLARATION", "conditions": [condition]}
        snapshot = {
            "schema": "jjamtong.service-source.v1", "metrics": {"failedFiles": 0},
            "methods": [method], "calls": [call],
            "edges": [{"source": "old-method", "target": "old-method",
                       "sites": [{"line": 0, "conditions": [condition]}]}],
            "endpoints": [{"id": "old-route", "handlerId": "old-method", "httpMethod": "GET",
                           "path": "/summary", "module": "generated sources", "source": {"path": path, "line": 0}}],
        }
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "legacy.json"
            output.write_text(json.dumps(snapshot), encoding="utf-8")
            workspace = SourceWorkspace(output)
            detail = workspace.method({"id": "old-method"})
            self.assertEqual(detail["method"]["line"], 0)
            self.assertEqual(detail["calls"], [call])
            self.assertEqual(workspace.endpoints({})["items"][0]["source"], {"path": path, "line": 0})
            self.assertEqual(workspace.graph({"method_id": "old-method"})["edges"], snapshot["edges"])


@unittest.skipUnless((JAVA_HOME / "bin/javac").is_file(), "An explicit JDK 21 installation is required")
class CollectorContractTests(unittest.TestCase):
    def test_stacked_mappings_do_not_invent_routes_or_positions(self):
        sources = {
            "packages/timing/src/main/java/calendars/DayPlans.java": """package calendars;
import org.springframework.web.bind.annotation.*;
@RequestMapping("/ledger")
class DayPlans {
    @GetMapping("/morning")
    @PostMapping("/evening")
    void stackedHandler() {}

    @RequestMapping(path={"/preview", "/review"}, method={RequestMethod.GET, RequestMethod.PUT})
    void supportedHandler() {}
}
""",
            "src/main/java/warehouse/Reserve.java": """package warehouse;
// The source collector parses declarations even if a build would reject duplicate annotations.
@org.springframework.web.bind.annotation.RequestMapping("/north")
@org.springframework.web.bind.annotation.RequestMapping("/south")
class Reserve {
    @org.springframework.web.bind.annotation.DeleteMapping("/allocation")
    void stackedControllerHandler() {}
}
""",
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "app"
            for relative, source in sources.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")
            output = Path(temp) / "snapshot.json"
            run = subprocess.run(
                ["python3", "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
                 "--output", str(output), "--java-home", str(JAVA_HOME), "--deadline", "40"],
                cwd=REPO, text=True, capture_output=True, timeout=80,
            )
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["metrics"]["failedFiles"], 0)
            self.assertCountEqual([method["name"] for method in snapshot["methods"]],
                                  ["stackedHandler", "stackedControllerHandler", "supportedHandler"])
            self.assertCountEqual(
                [(route["httpMethod"], route["path"], route["source"]["line"]) for route in snapshot["endpoints"]],
                [(verb, f"/ledger/{path}", 9) for verb in ("GET", "PUT") for path in ("preview", "review")],
            )
            limits = {limit["code"]: limit["count"] for limit in snapshot["limitations"]}
            self.assertEqual(limits.get("ROUTE_MULTIPLE_MAPPINGS_UNSUPPORTED"), 2)

    def test_exact_source_positions_keep_legacy_method_identity_after_line_moves(self):
        fixtures = [
            (
                "src/main/java/tender/Intake.java", "root", "tender.Intake",
                '''package tender;
import org.springframework.web.bind.annotation.*;
class Intake {
    @Deprecated
    @PostMapping("/submit")
    boolean submit(boolean open) {
        if (
            open
        ) return this
            .approve();
        return false;
    }
    private boolean approve() { return true; }
}
''',
                "submit", "(boolean)", "approve", "/submit", (6, 5, 10, 8, 13), "if", "then",
            ),
            (
                "jobs/pricing engine/src/main/java/catalog/Quotes.java",
                "jobs/pricing engine", "catalog.Quotes.Handler",
                '''package catalog;
class Quotes {
    @org.springframework.web.bind.annotation.RequestMapping("/quotes")
    static class Handler {
        @org.springframework.web.bind.annotation.GetMapping(path="/current")
        public int
        quote(boolean fresh) {
            return fresh
                ? calculate()
                : 0;
        }
        private int calculate() { return 9; }
    }
}
''',
                "quote", "(boolean)", "calculate", "/quotes/current", (7, 5, 9, 8, 12), "ternary", "true",
            ),
        ]
        for relative, module, owner, source, entry, signature, target, path, lines, kind, branch in fixtures:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "app"
                source_file = root / relative
                source_file.parent.mkdir(parents=True)
                entry_key = f"{module}:{owner}#{entry}{signature}@{relative}:0"
                target_key = f"{module}:{owner}#{target}()@{relative}:0"
                expected_entry = hashlib.sha256(entry_key.encode()).hexdigest()
                expected_target = hashlib.sha256(target_key.encode()).hexdigest()
                positions = []
                for offset, content in ((0, source), (2, source.replace("\n", "\n\n// move declarations\n", 1))):
                    source_file.write_text(content, encoding="utf-8")
                    output = Path(temp) / f"snapshot-{offset}.json"
                    run = subprocess.run(
                        ["python3", "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
                         "--output", str(output), "--java-home", str(JAVA_HOME), "--deadline", "40"],
                        cwd=REPO, text=True, capture_output=True, timeout=80,
                    )
                    self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                    workspace = SourceWorkspace(output)
                    self.assertEqual(set(workspace.index), {expected_entry, expected_target})
                    method = workspace.method({"id": expected_entry})
                    route, = workspace.endpoints({})["items"]
                    self.assertEqual(route["path"], path)
                    self.assertEqual(route["handlerId"], expected_entry)
                    call, = method["calls"]
                    self.assertEqual(call["target"], expected_target)
                    edge, = workspace.graph({"method_id": expected_entry})["edges"]
                    self.assertEqual(edge["target"], expected_target)
                    site, = edge["sites"]
                    self.assertEqual((site["line"], site["conditions"]), (call["line"], call["conditions"]))
                    guard, = call["conditions"]
                    self.assertEqual((guard["kind"], guard["branch"]), (kind, branch))
                    self.assertEqual((method["method"]["path"], route["source"]["path"], call["path"]), (relative,) * 3)
                    positions.append(
                        (method["method"]["line"], route["source"]["line"], call["line"],
                         guard.get("line", 0), workspace.index[expected_target]["line"])
                    )

                self.assertEqual(positions, [lines, tuple(line + 2 for line in lines)])

    def test_source_routes_call_identity_and_branch_context(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "app"
            package = root / "web/src/main/java/sample"
            package.mkdir(parents=True)
            (package / "Api.java").write_text('''package sample;
import org.springframework.web.bind.annotation.*;
@RestController @RequestMapping(path={"/v1", "/v2"})
class Api {
  private String name;
  @GetMapping(path={"/posts/{id}", "/entries/{id}"})
  public String read(String id) {
    if (allowed()) return helper(id);
    else return helper(2);
  }
  @GetMapping public String health() { return "ok"; }
  @RequestMapping(path="/write", method={RequestMethod.POST, RequestMethod.PUT})
  public void write() { System.out.println("must-never-serialize"); }
  public void unmapped() { helper(1); }
  private boolean allowed() { return true; }
  private String helper(String value) { return value; }
  private String helper(int value) { return "x"; }
  public String getName() { return name; }
  public String compute() { return helper("must-never-serialize"); }
  public void deferred() { Runnable r = () -> helper(4); }
  public void guarded() {
    if ("must-never-serialize\\\"escape".isEmpty()) helper(3);
  }
  public void textBlockGuarded() {
    if (("""
must-never-serialize-text-block
""").isEmpty()) helper(5);
  }
}
interface Contract { String query(); }
''', encoding="utf-8")
            (package / "Other.java").write_text('''package sample;
@interface FakeMapping { }
class Other { @FakeMapping public void notHttp() { } }
''')
            output = Path(temp) / "snapshot.json"
            run = subprocess.run(["python3", "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
                                  "--output", str(output), "--java-home", str(JAVA_HOME), "--deadline", "40"],
                                 cwd=REPO, text=True, capture_output=True, timeout=80)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            data = json.loads(output.read_text())
            workspace = SourceWorkspace(output)  # Every edge must resolve to a known source node.
            routes = data["endpoints"]
            self.assertEqual(len(routes), 10)
            self.assertEqual({r["httpMethod"] for r in routes}, {"GET", "POST", "PUT"})
            self.assertTrue(all(r["resolution"] == "literal" for r in routes))
            methods = {m["id"]: m for m in data["methods"]}
            self.assertEqual({methods[r["handlerId"]]["name"] for r in routes}, {"read", "health", "write"})
            self.assertTrue(all(m["path"].startswith("web/src/main/java/") for m in methods.values()))
            read = next(m for m in methods.values() if m["name"] == "read")
            edges = workspace.graph({"method_id": read["id"]})["edges"]
            helper_edges = [e for e in edges if methods[e["target"]]["name"] == "helper"]
            self.assertEqual(len({e["target"] for e in helper_edges}), 2, "Overloads need exact distinct identities")
            self.assertEqual({s["conditions"][0]["branch"] for e in helper_edges for s in e["sites"]}, {"then", "else"})
            predicate_edges = [e for e in edges if methods[e["target"]]["name"] == "allowed"]
            self.assertEqual(len(predicate_edges), 1)
            self.assertEqual(predicate_edges[0]["sites"][0]["conditions"], [], "Evaluating a predicate does not take its branch")
            deferred = next(m for m in methods.values() if m["name"] == "deferred")
            self.assertEqual(workspace.graph({"method_id": deferred["id"]})["edges"], [], "Lambda execution is not its enclosing method's execution")
            query = next(m for m in methods.values() if m["name"] == "query")
            self.assertTrue(query["abstract"])
            self.assertFalse(data.get("diagnostics", {}).get(query["id"]), "An interface declaration is valid")
            compute = next(m for m in methods.values() if m["name"] == "compute")
            self.assertNotIn("simple-accessor", compute["noiseReasons"])
            self.assertNotIn("must-never-serialize", output.read_text())
            text_block = next(m for m in methods.values() if m["name"] == "textBlockGuarded")
            text_block_call = next(c for c in data["calls"] if c["source"] == text_block["id"] and c["expression"] == "helper(…)")
            self.assertIn("<text-block>", text_block_call["conditions"][0]["expression"])
            provenance = data["provenance"]
            self.assertEqual(provenance["analyzerImplementationSha256"], hashlib.sha256((REPO / "jjamtong/tools/service_analysis/SourceIndex.java").read_bytes()).hexdigest())
            self.assertEqual(provenance["launcherImplementationSha256"], hashlib.sha256((REPO / "jjamtong/tools/service_analysis/collect.py").read_bytes()).hexdigest())
            self.assertGreater(data["metrics"]["maxRssBytes"], 0)
            calls = data["calls"]
            self.assertTrue(any(c["resolution"] == "EXTERNAL_DECLARATION" for c in calls))
            self.assertTrue(any(c["resolution"] == "DEFERRED_LAMBDA" for c in calls))
            self.assertTrue(all("line" in c and "expression" in c for c in calls))

    def test_only_spring_mapping_annotations_define_routes(self):
        sources = {
            "contracts/src/main/java/acme/labels/GetMapping.java": """package acme.labels;
public @interface GetMapping { String value(); }
""",
            "gateway/src/main/java/gateway/Endpoints.java": """package gateway;
import org.springframework.web.bind.annotation.*;
class Endpoints {
  @GetMapping("/wildcard") void wildcard() {}
  @org.springframework.web.bind.annotation.GetMapping("/qualified") void qualified() {}
  @acme.labels.GetMapping("/foreign-qualified") void foreign() {}
}
""",
            "gateway/src/main/java/gateway/Imported.java": """package gateway;
import org.springframework.web.bind.annotation.*;
import acme.labels.GetMapping;
class Imported {
  @GetMapping("/foreign-import") void foreign() {}
}
""",
            "worker/src/main/java/jobs/Commands.java": """package jobs;
import org.springframework.web.bind.annotation.PostMapping;
import acme.labels.*;
class Commands {
  @PostMapping("/explicit") void explicit() {}
  class Local {
    @interface PostMapping { String value(); }
    @PostMapping("/foreign-nested") void foreign() {}
  }
}
""",
            "worker/src/main/java/jobs/Conflicting.java": """package jobs;
import org.springframework.web.bind.annotation.*;
import acme.labels.*;
class Conflicting {
  @GetMapping("/ambiguous") void ambiguous() {}
}
""",
            "contracts/src/main/java/acme/layout/RouteTemplates.java": """package acme.layout;
public interface RouteTemplates {
  @interface GetMapping { String value(); }
}
""",
            "worker/src/main/java/jobs/WorkerBase.java": """package jobs;
import acme.layout.RouteTemplates;
abstract class WorkerBase implements RouteTemplates {
  private @interface PostMapping { String value(); }
}
""",
            "worker/src/main/java/jobs/Inherited.java": """package jobs;
import org.springframework.web.bind.annotation.*;
class Inherited extends WorkerBase {
  @GetMapping("/foreign-inherited") void foreign() {}
  @PostMapping("/subclass-route") void real() {}
  @org.springframework.web.bind.annotation.GetMapping("/qualified-inherited") void qualified() {}
}
""",
            "contracts/src/main/java/acme/layout/InternalRoutes.java": """package acme.layout;
public class InternalRoutes {
  @interface DeleteMapping { String value(); }
  protected @interface PatchMapping { String value(); }
}
""",
            "worker/src/main/java/jobs/CrossPackageRoutes.java": """package jobs;
import acme.layout.InternalRoutes;
import org.springframework.web.bind.annotation.*;
public class CrossPackageRoutes extends InternalRoutes {
  @DeleteMapping("/different-package") void real() {}
  @PatchMapping("/foreign-protected") void foreign() {}
}
""",
            "worker/src/main/java/acme/layout/PackageRoutes.java": """package acme.layout;
import org.springframework.web.bind.annotation.*;
class PackageRoutes extends InternalRoutes {
  @DeleteMapping("/foreign-same-package") void foreign() {}
}
class ReturnedRoutes extends jobs.CrossPackageRoutes {
  @DeleteMapping("/through-different-package") void real() {}
}
""",
            "worker/src/main/java/peer/PackageScoped.java": """package peer;
import org.springframework.web.bind.annotation.*;
class PackageScoped {
  @GetMapping("/foreign-package") void foreign() {}
}
""",
            "worker/src/main/java/peer/GetMapping.java": """package peer;
@interface GetMapping { String value(); }
""",
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "app"
            for relative, source in sources.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")
            output = Path(temp) / "snapshot.json"
            run = subprocess.run(["python3", "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
                                  "--output", str(output), "--java-home", str(JAVA_HOME), "--deadline", "40"],
                                 cwd=REPO, text=True, capture_output=True, timeout=80)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            data = json.loads(output.read_text())
            self.assertEqual(data["metrics"]["failedFiles"], 0)
            self.assertCountEqual(
                [(route["httpMethod"], route["path"]) for route in data["endpoints"]],
                [("GET", "/wildcard"), ("GET", "/qualified"), ("POST", "/explicit"),
                 ("POST", "/subclass-route"), ("GET", "/qualified-inherited"),
                 ("DELETE", "/different-package"), ("DELETE", "/through-different-package")],
            )
            self.assertIn("ROUTE_MAPPING_UNSUPPORTED", {item["code"] for item in data["limitations"]})

    def test_parse_failure_keeps_relative_path_and_does_not_mutate_previous_output_on_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "app"
            package = root / "mod/src/main/java/example"
            package.mkdir(parents=True)
            (package / "Broken.java").write_text("package example; class Broken { void missing( }")
            output = Path(temp) / "snapshot.json"
            command = ["python3", "-m", "jjamtong.tools.service_analysis.collect", "--source", str(root),
                       "--output", str(output), "--java-home", str(JAVA_HOME)]
            run = subprocess.run(command, cwd=REPO, text=True, capture_output=True, timeout=80)
            self.assertEqual(run.returncode, 0, run.stderr)
            data = json.loads(output.read_text())
            self.assertEqual(data["metrics"]["failedFiles"], 1)
            self.assertEqual(data["fileDiagnostics"][0]["path"], "mod/src/main/java/example/Broken.java")
            self.assertEqual(data["modules"][0]["sourceFiles"], 1)
            saved = output.read_bytes()
            run = subprocess.run(command + ["--deadline", "0"], cwd=REPO, capture_output=True, timeout=5)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(output.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()
