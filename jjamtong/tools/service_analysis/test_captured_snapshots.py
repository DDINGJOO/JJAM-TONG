"""Regression coverage for source and runtime configuration captured by a caller."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .runtime import MAX_CONFIG_BYTES, SourceRuntimeWorkspace
from .workspace import Snapshot, SourceWorkspace


def source_payload(label):
    module = "module-" + label
    return json.dumps({
        "schema": "jjamtong.service-source.v1",
        "service": {"name": "service-" + label, "revision": "revision-" + label,
                    "sourceSha256": "source-" + label, "capturedAt": "now", "scope": "SOURCE_DECLARATIONS"},
        "metrics": {"sourceFiles": 1, "parsedFiles": 1, "failedFiles": 0},
        "modules": [{"id": module}], "limitations": [],
        "methods": [{"id": "handler-" + label, "module": module, "className": "example." + label,
                     "name": "handle", "signature": "()", "path": "odd-layout/" + label + ".java",
                     "line": 1, "kind": "method", "visibility": "public", "abstract": False,
                     "static": False, "noiseReasons": []}],
        "endpoints": [{"id": "route-" + label, "module": module, "httpMethod": "GET",
                       "path": "/" + label, "controller": "example." + label,
                       "handlerId": "handler-" + label}],
        "edges": [], "calls": [], "diagnostics": {}, "provenance": {},
    }, separators=(",", ":")).encode("utf-8")


def runtime_payload(label):
    return json.dumps({
        "schema": "jjamtong.service-runtime-binding.v1",
        "bindings": [{
            "version": "current", "sourceRoot": "unrelated-" + label + "/project",
            "repository": "https://example.invalid/" + label, "revision": "revision-" + label,
            "module": "module-" + label, "index": "unrelated-" + label + "/index.json",
            "manifest": "unrelated-" + label + "/manifest.json", "artifact": "unrelated-" + label + "/artifact.bin",
            "tenant": "tenant-" + label, "sourceId": "source-" + label,
            "ref": {"runId": "run-" + label, "indexSha256": "a" * 64},
        }],
    }, separators=(",", ":")).encode("utf-8")


class CapturedSnapshotTest(unittest.TestCase):
    def test_source_current_and_baseline_are_captured_before_paths_change(self):
        with tempfile.TemporaryDirectory() as directory:
            current_path = Path(directory) / "current.json"
            baseline_path = Path(directory) / "baseline.json"
            current_path.write_bytes(source_payload("current"))
            baseline_path.write_bytes(source_payload("baseline"))
            current, baseline = current_path.read_bytes(), baseline_path.read_bytes()
            current_path.write_bytes(source_payload("replacement"))
            baseline_path.unlink()

            workspace = SourceWorkspace.from_bytes(current, baseline)

        self.assertEqual("service-current", workspace.summary({})["service"]["name"])
        self.assertEqual("service-baseline", workspace.baseline.data["service"]["name"])

    def test_byte_constructors_do_not_read_or_open_paths(self):
        current, baseline, config = source_payload("alpha"), source_payload("beta"), runtime_payload("alpha")
        with patch("jjamtong.tools.service_analysis.workspace.Path.read_text", side_effect=AssertionError("path read")), \
             patch("jjamtong.tools.service_analysis.workspace.Path.open", side_effect=AssertionError("path open")), \
             patch("jjamtong.tools.service_analysis.runtime.Path.read_text", side_effect=AssertionError("path read")), \
             patch("jjamtong.tools.service_analysis.runtime.Path.open", side_effect=AssertionError("path open")):
            source = SourceWorkspace.from_bytes(current, baseline)
            runtime = SourceRuntimeWorkspace.from_bytes(source, config)

        self.assertEqual("service-alpha", source.summary({})["service"]["name"])
        self.assertEqual("run-alpha", runtime.bindings["current"]["ref"]["runId"])

    def test_runtime_configuration_is_captured_before_its_path_is_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "runtime.json"
            config_path.write_bytes(runtime_payload("first"))
            captured = config_path.read_bytes()
            config_path.write_bytes(runtime_payload("second"))
            source = SourceWorkspace.from_bytes(source_payload("first"))
            runtime = SourceRuntimeWorkspace.from_bytes(source, captured)

        self.assertEqual("run-first", runtime.bindings["current"]["ref"]["runId"])
        self.assertEqual("module-first", runtime.bindings["current"]["module"])

    def test_malformed_or_over_budget_byte_inputs_are_rejected(self):
        for payload in (b"{", b"[]", "not-immutable-bytes"):
            with self.assertRaises(ValueError):
                Snapshot.from_bytes(payload, "current")
        for payload in (b"{", b" " * (MAX_CONFIG_BYTES + 1)):
            with self.assertRaises(ValueError):
                SourceRuntimeWorkspace.from_bytes(SourceWorkspace.from_bytes(source_payload("limit")), payload)

    def test_path_apis_match_the_captured_byte_constructors(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path, config_path = Path(directory) / "source.json", Path(directory) / "runtime.json"
            source_path.write_bytes(source_payload("portable"))
            config_path.write_bytes(runtime_payload("portable"))
            from_path = SourceWorkspace(source_path)
            from_bytes = SourceWorkspace.from_bytes(source_path.read_bytes())
            runtime_path = SourceRuntimeWorkspace(from_path, config_path)
            runtime_bytes = SourceRuntimeWorkspace.from_bytes(from_bytes, config_path.read_bytes())

        self.assertEqual(from_path.summary({}), from_bytes.summary({}))
        self.assertEqual(runtime_path.bindings, runtime_bytes.bindings)


if __name__ == "__main__":
    unittest.main()
