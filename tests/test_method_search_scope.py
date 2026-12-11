"""Method search and summary over two captured synthetic source layouts."""
import json
from pathlib import Path
import tempfile
import unittest

from tools.service_analysis.workspace import SourceWorkspace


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
        for field in ("schema", "service", "metrics", "modules", "limitations",
                      "provenance", "fileDiagnostics"):
            self.assertEqual(summary[field], data[field], field)
        self.assertEqual(summary["fileDiagnosticCount"], len(data["fileDiagnostics"]))

    def assert_search(self, workspace, data, query, *, items=(), hidden=0):
        with self.subTest(query=query):
            result = workspace.methods(query)
            self.assertEqual([method["id"] for method in result["items"]],
                             [method["id"] for method in items])
            self.assertEqual(result["total"], len(items))
            self.assertEqual(result["hiddenCount"], hidden)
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

        self.assert_search(workspace, data, {"q": "publishLabel"}, items=[labels["publishLabel"]])
        self.assert_search(workspace, data, {"q": "validateLabel", "include_private": "false"}, hidden=1)
        self.assert_search(workspace, data, {"q": "validateLabel", "include_private": "true"},
                           items=[labels["validateLabel"]])
        self.assert_search(workspace, data, {"q": "previewLabel"}, hidden=1)
        self.assert_search(workspace, data, {"q": "previewLabel", "focus": "all"},
                           items=[labels["previewLabel"]])
        self.assert_search(workspace, data, {"q": "retireLabel", "include_private": "false"})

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
        workspace = self.workspace(data)
        self.assert_summary(workspace, data)
        query = {"q": "validateParcel", "include_private": "false"}

        self.assert_search(workspace, data, query, items=[audit["validateParcel"]], hidden=1)
        self.assert_search(workspace, data, dict(query, module="shared/audit"),
                           items=[audit["validateParcel"]])
        self.assert_search(workspace, data, dict(query, module="services/dispatch"), hidden=1)
        self.assert_search(workspace, data, dict(query, module="services/dispatch", include_private="true"),
                           items=[dispatch["validateParcel"]])
        self.assert_search(workspace, data, dict(query, module="services/dispatch", q="recoverMissingParcel"))


if __name__ == "__main__":
    unittest.main()
