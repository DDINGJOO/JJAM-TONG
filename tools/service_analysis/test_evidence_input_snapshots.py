"""Regression coverage for v2 captured evidence-input parsing."""
import json
from pathlib import Path
from unittest import mock
import unittest

from .evidence_inputs import EvidenceInputsWorkspace, MAX_INPUT_BYTES
from . import test_evidence_inputs


class EvidenceInputSnapshotsTest(unittest.TestCase):
    def setUp(self):
        self.case = test_evidence_inputs.EvidenceInputsWorkspaceTest()
        self.case.setUp()

    def tearDown(self):
        self.case.tearDown()

    def _ref(self):
        return {"runId": "run", "indexSha256": json.loads(self.case.fixture.index.read_text())["indexSha256"]}

    def _config(self, bindings):
        return json.dumps({"schema": "jjamtong.service-evidence-inputs.v1", "bindings": bindings}, separators=(",", ":")).encode()

    def _binding(self, version, *, logs=None, sbom=None):
        value = {"version": version, "ref": self._ref()}
        if logs is not None:
            value["logs"] = {"input": logs, "tenant": self.case.fixture.workspace._verify("current")[0]["binding"]["tenant"],
                             "source": "captured-export", "telemetryConfigSha256": "c" * 64}
        if sbom is not None:
            value["sbom"] = {"input": sbom, "documentSha256": "d" * 64,
                             "artifactSha256": self.case.identity["artifactSha256"]}
        return value

    def _workspace(self, bindings):
        return EvidenceInputsWorkspace(self.case.fixture.workspace.source_workspace, self.case.fixture.config,
                                       self.case.fixture.store, evidence_bindings=bindings)

    def test_inherited_constructor_returns_complete_configured_or_unconfigured_facade(self):
        source = self.case.fixture.workspace.source_workspace
        runtime = self.case.fixture.config.read_bytes()
        config = self._config([self._binding("current", logs="exports/logs.json")])
        payload = json.dumps(self.case._log()).encode()
        with mock.patch.object(Path, "open", side_effect=AssertionError("unexpected path open")):
            empty = EvidenceInputsWorkspace.from_bytes(source, None)
            workspace = EvidenceInputsWorkspace.from_bytes(
                source, runtime, self.case.fixture.store,
                evidence_config_payload=config, input_bytes={"exports/logs.json": payload})
            with self.assertRaises(ValueError):
                EvidenceInputsWorkspace.from_bytes(source, None, input_bytes={"unused": b"{}"})
        self.assertEqual("NOT_CONFIGURED", empty.evidence_inputs({"method_id": "handler"})["logs"]["status"])
        self.assertEqual("MATCHED", workspace.evidence_inputs({"method_id": "handler"})["logs"]["status"])

    def test_captured_bytes_survive_replacement_and_deletion_without_path_io(self):
        captured_path = self.case.base / "moved-layout" / "input.json"
        captured_path.parent.mkdir()
        log_bytes = json.dumps(self.case._log()).encode()
        captured_path.write_bytes(log_bytes)
        config = self._config([self._binding("current", logs="exports/observed.json")])
        supplied = {"exports/observed.json": captured_path.read_bytes()}
        captured_path.write_text("{")
        captured_path.unlink()
        with mock.patch.object(Path, "open", side_effect=AssertionError("unexpected path open")), \
             mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected path read")):
            bindings = EvidenceInputsWorkspace.bindings_from_bytes(config, supplied)
        result = self._workspace(bindings).evidence_inputs({"method_id": "handler"})
        self.assertEqual("MATCHED", result["logs"]["status"])
        self.assertEqual(("exports/observed.json",), EvidenceInputsWorkspace.evidence_input_paths(config))

    def test_shared_raw_input_is_one_snapshot_for_current_and_baseline(self):
        config = self._config([self._binding("current", logs="shared.json"),
                               self._binding("baseline", logs="shared.json")])
        payload = json.dumps(self.case._log()).encode()
        bindings = EvidenceInputsWorkspace.bindings_from_bytes(config, {"shared.json": payload})
        self.assertIs(bindings["current"]["logs"]["bytes"], bindings["baseline"]["logs"]["bytes"])
        self.assertEqual(payload, bindings["current"]["logs"]["bytes"])

    def test_unrelated_layout_and_canonical_raw_names_are_supported(self):
        config = self._config([self._binding("current", logs="different/module/export.log")])
        self.assertEqual(("different/module/export.log",), EvidenceInputsWorkspace.evidence_input_paths(config))
        bindings = EvidenceInputsWorkspace.bindings_from_bytes(config, {"different/module/export.log": b"{}"})
        self.assertEqual(b"{}", bindings["current"]["logs"]["bytes"])

    def test_invalid_paths_config_and_exact_input_map_are_rejected(self):
        valid = self._config([self._binding("current", logs="logs.json")])
        for name in ("/absolute.json", "back\\slash.json", "", "./logs.json", "a/../logs.json", "a//logs.json"):
            with self.subTest(name=name):
                config = self._config([self._binding("current", logs=name)])
                with self.assertRaisesRegex(ValueError, "Invalid evidence inputs configuration"):
                    EvidenceInputsWorkspace.evidence_input_paths(config)
        for config in (b'{"schema":"jjamtong.service-evidence-inputs.v1","schema":"again","bindings":[]}',
                       b'{"schema":"jjamtong.service-evidence-inputs.v1","bindings":[NaN]}',
                       b"[" * 2000 + b"0" + b"]" * 2000):
            with self.subTest(config=config[:20]):
                with self.assertRaisesRegex(ValueError, "Invalid evidence inputs configuration"):
                    EvidenceInputsWorkspace.bindings_from_bytes(config, {})
        for supplied in ({}, {"logs.json": b"{}", "extra.json": b"{}"}, {"logs.json": bytearray(b"{}")}, {1: b"{}"}):
            with self.subTest(supplied=repr(supplied)[:40]):
                with self.assertRaisesRegex(ValueError, "Invalid evidence input bytes"):
                    EvidenceInputsWorkspace.bindings_from_bytes(valid, supplied)

    def test_config_and_input_budget_edges(self):
        base = self._config([self._binding("current", logs="logs.json")])
        exact_config = base + b" " * (1024 * 1024 - len(base))
        self.assertEqual(("logs.json",), EvidenceInputsWorkspace.evidence_input_paths(exact_config))
        with self.assertRaisesRegex(ValueError, "Invalid evidence inputs configuration"):
            EvidenceInputsWorkspace.evidence_input_paths(exact_config + b" ")
        self.assertEqual(MAX_INPUT_BYTES, len(EvidenceInputsWorkspace.bindings_from_bytes(base, {"logs.json": b"x" * MAX_INPUT_BYTES})["current"]["logs"]["bytes"]))
        with self.assertRaisesRegex(ValueError, "Invalid evidence input bytes"):
            EvidenceInputsWorkspace.bindings_from_bytes(base, {"logs.json": b"x" * (MAX_INPUT_BYTES + 1)})

    def test_aggregate_limit_accepts_exact_four_inputs_and_rejects_plus_one(self):
        config = self._config([self._binding("current", logs="one", sbom="two"),
                               self._binding("baseline", logs="three", sbom="four")])
        exact = {name: b"x" * MAX_INPUT_BYTES for name in ("one", "two", "three", "four")}
        self.assertEqual(("one", "two", "three", "four"), EvidenceInputsWorkspace.evidence_input_paths(config))
        self.assertIn("sbom", EvidenceInputsWorkspace.bindings_from_bytes(config, exact)["current"])
        excess = dict(exact); excess["four"] = b"x" * (MAX_INPUT_BYTES + 1)
        with self.assertRaisesRegex(ValueError, "Invalid evidence input bytes"):
            EvidenceInputsWorkspace.bindings_from_bytes(config, excess)


if __name__ == "__main__":
    unittest.main()
