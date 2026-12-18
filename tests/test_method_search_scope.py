"""Method search and summary over two captured synthetic source layouts."""
import json
from pathlib import Path
import tempfile
import unittest

from jjamtong.tools.service_analysis.workspace import SourceWorkspace


def declarations(module, class_name, path, **visibilities):
    return {
        name: {
            "id": f"{module}:{class_name}#{name}()",
            "module": module,
            "className": class_name,
            "name": name,
            "signature": "()",
            "path": path,
            "kind": "method",
            "visibility": visibility,
            "noiseReasons": [],
        }
        for name, visibility in visibilities.items()
    }


def source_edge(source, target):
    return {"source": source["id"], "target": target["id"], "kind": "source-resolved"}


def snapshot(name, source_hash, modules, methods, edges, file_diagnostics=()):
    source_files = sum(module["sourceFiles"] for module in modules)
    failed_files = len(file_diagnostics)
    return {
        "schema": "jjamtong.service-source.v1",
        "service": {
            "name": name,
            "sourceSha256": source_hash,
            "scope": "SOURCE_DECLARATIONS",
            "runtime": "not-collected",
            "artifact": "not-linked",
        },
        "metrics": {
            "sourceFiles": source_files,
            "parsedFiles": source_files - failed_files,
            "failedFiles": failed_files,
            "methodCount": len(methods),
        },
        "modules": modules,
        "methods": methods,
        "endpoints": [],
        "edges": edges,
        "fileDiagnostics": list(file_diagnostics),
        "limitations": [
            {"code": "PARSE_FAILURE", "count": failed_files,
             "message": "A Java source file could not be parsed completely."}
        ] if failed_files else [],
        "provenance": {
            "parser": "JavaParser 3.28.2",
            "parsePolicy": "JAVA_21; unsuccessful or partial parse rejected",
        },
    }


class MethodSearchScopeTest(unittest.TestCase):
    def workspace(self, data):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "snapshot.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return SourceWorkspace(path)

    def assert_summary(self, workspace, data):
        summary = workspace.summary({})
        for field in ("schema", "service", "modules", "limitations", "provenance"):
            self.assertEqual(summary[field], data[field], field)
        # Only the summary augments the captured metrics with a derived inventory.
        classes = {(method["module"], method["className"]) for method in data["methods"]}
        self.assertEqual(summary["metrics"], {**data["metrics"], "methodBearingClassCount": len(classes)})
        self.assertEqual(workspace.current.data["metrics"], data["metrics"])
        self.assertEqual(summary["fileDiagnostics"], data["fileDiagnostics"][:100])
        self.assertEqual(summary["fileDiagnosticCount"], len(data["fileDiagnostics"]))

    def assert_search(self, workspace, data, query, *, items=(), hidden=0,
                      match_status="MATCHES", parse_status="NO_RECORDED_FAILURES",
                      total=None, offset=0, limit=80, has_more=False, filters=None):
        with self.subTest(query=query):
            result = json.loads(json.dumps(workspace.methods(query)))
            self.assertEqual([method["id"] for method in result["items"]],
                             [method["id"] for method in items])
            self.assertEqual(result["total"], len(items) if total is None else total)
            self.assertEqual(result["hiddenCount"], hidden)
            self.assertEqual((result["offset"], result["limit"], result["hasMore"]),
                             (offset, limit, has_more))
            self.assertEqual(result["matchStatus"], match_status)
            if filters is not None:
                self.assertEqual(result["filters"], filters)
            context = result["snapshot"]
            for field in ("schema", "service", "metrics", "limitations"):
                self.assertEqual(context[field], data.get(field), field)
            self.assertEqual(context["provenance"], data.get("provenance", {}))
            failures = data.get("fileDiagnostics", [])
            self.assertNotIn("fileDiagnostics", context)
            self.assertEqual(context["fileDiagnosticCount"], len(failures))
            module_ids = [module["id"] for module in data["modules"]]
            self.assertEqual(context["moduleIds"], module_ids[:100])
            self.assertEqual(context["moduleCount"], len(module_ids))
            self.assertEqual(context["parseStatus"], parse_status)
            if all(field in data for field in ("metrics", "limitations", "fileDiagnostics")):
                self.assert_summary(workspace, data)

    def test_root_module_distinguishes_hidden_declarations_from_no_match(self):
        labels = declarations(
            "root", "catalog.LabelBook", "src/main/java/catalog/LabelBook.java",
            publishLabel="public", validateLabel="private", previewLabel="public",
        )
        data = snapshot(
            "label-book", "03fea8b51acfcf61f4d79beb921cd8f5b60626e8c36c9e571fde75d14897bf18",
            [{"id": "root", "name": "root", "sourceFiles": 1, "methods": 3, "routes": 0}],
            list(labels.values()), [source_edge(labels["publishLabel"], labels["validateLabel"])],
        )
        workspace = self.workspace(data)
        self.assert_summary(workspace, data)

        self.assert_search(workspace, data, {"q": "  PUBLISHLabel  "}, items=[labels["publishLabel"]],
                           filters={"module": None, "q": "publishlabel", "focus": "connected",
                                    "include_private": True})
        self.assert_search(workspace, data, {"q": "validateLabel", "include_private": "false"},
                           hidden=1, match_status="FILTERED_OUT")
        self.assert_search(workspace, data, {"q": "validateLabel", "include_private": "true"},
                           items=[labels["validateLabel"]])
        self.assert_search(workspace, data, {"q": "previewLabel"}, hidden=1, match_status="FILTERED_OUT")
        self.assert_search(workspace, data, {"q": "previewLabel", "focus": "all"},
                           items=[labels["previewLabel"]])
        self.assert_search(workspace, data, {"q": "retireLabel", "include_private": "false"},
                           match_status="NO_COLLECTED_MATCH")
        self.assert_search(workspace, data, {"q": "Label", "focus": "all", "limit": "1"},
                           items=[labels["previewLabel"]], total=3, limit=1, has_more=True)
        self.assert_search(workspace, data, {"q": "Label", "focus": "all", "offset": "3", "limit": "1"},
                           match_status="OUT_OF_RANGE", total=3, offset=3, limit=1)
        self.assert_summary(workspace, data)

    def test_nested_modules_keep_partial_collection_evidence_for_the_same_snapshot(self):
        dispatch = declarations(
            "services/dispatch", "routing.ParcelFlow",
            "services/dispatch/src/main/java/routing/ParcelFlow.java",
            submitParcel="public", validateParcel="private", previewParcel="public",
        )
        audit = declarations(
            "shared/audit", "history.ParcelLedger",
            "shared/audit/src/main/java/history/ParcelLedger.java",
            recordParcel="public", validateParcel="public",
        )
        data = snapshot(
            "parcel-flow", "6d7ff0fb63fd2dcc3c5ea9888242b6d3fe1a9f78a13f61ce281ec1babd2fb59d",
            [
                {"id": "services/dispatch", "name": "services/dispatch", "sourceFiles": 2,
                 "methods": 3, "routes": 0},
                {"id": "shared/audit", "name": "shared/audit", "sourceFiles": 1,
                 "methods": 2, "routes": 0},
            ],
            [*dispatch.values(), *audit.values()],
            [source_edge(dispatch["submitParcel"], dispatch["validateParcel"]),
             source_edge(audit["recordParcel"], audit["validateParcel"])],
            [{"code": "PARSE_FAILURE", "module": "services/dispatch",
              "path": "services/dispatch/src/main/java/routing/UnparsedParcel.java",
              "message": "Source file could not be parsed completely; declarations and calls are unknown."}],
        )
        data["service"].update(revision="e" * 40, capturedAt="2026-11-14T00:00:00Z", dirty=True)
        workspace = self.workspace(data)
        self.assert_summary(workspace, data)
        query = {"q": "validateParcel", "include_private": "false"}

        self.assert_search(workspace, data, query, items=[audit["validateParcel"]], hidden=1,
                           parse_status="PARTIAL")
        self.assert_search(workspace, data, dict(query, module="shared/audit", focus="all"),
                           items=[audit["validateParcel"]], parse_status="PARTIAL",
                           filters={"module": "shared/audit", "q": "validateparcel", "focus": "all",
                                    "include_private": False})
        self.assert_search(workspace, data, dict(query, module="services/dispatch"), hidden=1,
                           match_status="FILTERED_OUT", parse_status="PARTIAL")
        self.assert_search(workspace, data, dict(query, module="services/dispatch", include_private="true"),
                           items=[dispatch["validateParcel"]], parse_status="PARTIAL")
        self.assert_search(workspace, data, dict(query, module="services/dispatch", q="recoverMissingParcel"),
                           match_status="NO_COLLECTED_MATCH", parse_status="PARTIAL")
        self.assert_summary(workspace, data)

    def test_summary_counts_same_named_classes_per_module_without_changing_search_metrics(self):
        modules = [{"id": name, "sourceFiles": 1} for name in ("lib", "plugins/remote")]
        methods = [
            declarations(module["id"], "shared.Mapper", module["id"] + "/Mapper.java", map="public")["map"]
            for module in modules
        ]
        data = snapshot("adapters", "a" * 64, modules, methods, [])
        workspace = self.workspace(data)
        self.assertEqual(workspace.summary({})["metrics"]["methodBearingClassCount"], 2)
        self.assert_search(workspace, data, {"module": "lib", "focus": "all"}, items=methods[:1])

    def test_legacy_snapshot_keeps_missing_version_and_collection_evidence_unknown(self):
        data = {"schema": "jjamtong.service-source.v1", "service": {"name": "old-catalog"},
                "modules": [], "methods": [], "endpoints": [], "edges": []}
        self.assert_search(self.workspace(data), data, {}, match_status="NO_COLLECTED_MATCH",
                           parse_status="UNKNOWN")

    def test_partial_snapshot_can_record_failed_files_without_diagnostics(self):
        data = snapshot("tide-book", "f" * 64,
                        [{"id": "ports", "name": "ports", "sourceFiles": 1, "methods": 0, "routes": 0}], [], [])
        data["metrics"].update(parsedFiles=0, failedFiles=1)
        del data["fileDiagnostics"]
        self.assert_search(self.workspace(data), data, {}, match_status="NO_COLLECTED_MATCH",
                           parse_status="PARTIAL")

    def test_search_bounds_module_scope_and_omits_raw_diagnostics(self):
        module = {"id": "channels/marine", "name": "marine", "sourceFiles": 101, "methods": 0, "routes": 0}
        failures = [
            {"code": "PARSE_FAILURE", "module": module["id"],
             "path": f"/private/collector-worktree/Signal{number}.java", "message": "Diagnostic marker."}
            for number in range(101)
        ]
        additional = [
            {"id": f"shared/signals-{number}", "sourceFiles": 1}
            for number in range(100)
        ]
        data = snapshot("tidal-signals", "c" * 64, [module, *additional], [], [], failures)
        workspace = self.workspace(data)
        self.assert_search(workspace, data, {"module": additional[-1]["id"]},
                           match_status="NO_COLLECTED_MATCH", parse_status="PARTIAL")
        result = json.dumps(workspace.methods({}))
        self.assertNotIn("/private/collector-worktree/", result)
        self.assertNotIn("Diagnostic marker.", result)

    def test_method_query_keeps_validation_errors(self):
        workspace = self.workspace(snapshot("empty", "a" * 64, [], [], []))
        for query, error in (
            ({"other": ""}, "Unsupported query field"),
            ({"q": "x" * 1501}, "Invalid query string"),
            ({"module": "missing"}, "Unknown module"),
            ({"focus": "invalid"}, "Unknown method filter"),
            ({"include_private": "yes"}, "Unknown method filter"),
            ({"offset": "1000001"}, "Invalid bounded integer"),
            ({"limit": "201"}, "Invalid bounded integer"),
        ):
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, error):
                workspace.methods(query)


if __name__ == "__main__":
    unittest.main()
