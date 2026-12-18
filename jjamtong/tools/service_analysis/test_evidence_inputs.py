import hashlib
import json
from pathlib import Path
import unittest

from jjamtong.tools.sbom_evidence import import_bytes
from .evidence_inputs import EvidenceInputsWorkspace
from .live import LiveSourceWorkspace, publish_workspace
from . import test_runtime


class EvidenceInputsWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_runtime.RuntimeWorkspaceTest()
        self.fixture.setUp()
        self.base = Path(self.fixture.tmp.name)
        self.identity = self.fixture.workspace._verify("current")[0]["identity"]
        self.trace_id = "a1" * 16

    def tearDown(self):
        self.fixture.tearDown()

    def _log(self):
        attrs = [{"key": "jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key),
                  "value": {"stringValue": value}} for key, value in self.identity.items()]
        attrs.append({"key": "jjamtong.config.sha256", "value": {"stringValue": "c" * 64}})
        return {"resourceLogs": [{"resource": {"attributes": attrs}, "scopeLogs": [{"logRecords": [{
            "timeUnixNano": "10", "severityNumber": 17, "traceId": self.trace_id, "spanId": "b2" * 8,
            "body": {"stringValue": "must-not-leak"}, "attributes": [{"key": "secret", "value": {"stringValue": "no"}}]
        }]}]}]}

    def _config(self, *, log=None, sbom=None, ref=None):
        entry = {"version": "current", "ref": ref or {"runId": "run", "indexSha256": json.loads(self.fixture.index.read_text())["indexSha256"]}}
        if log is not None:
            entry["logs"] = {"input": str(log), "tenant": self.fixture.workspace._verify("current")[0]["binding"]["tenant"], "source": "source-a", "telemetryConfigSha256": "c" * 64}
        if sbom is not None:
            data = json.loads(sbom.read_text())
            entry["sbom"] = {"input": str(sbom), "documentSha256": data["provenance"]["inputSha256"], "artifactSha256": self.identity["artifactSha256"]}
        path = self.base / "evidence-inputs.json"
        path.write_text(json.dumps({"schema": "jjamtong.service-evidence-inputs.v1", "bindings": [entry]}))
        return path

    def _workspace(self, config=None):
        return EvidenceInputsWorkspace(self.fixture.workspace.source_workspace, self.fixture.config, self.fixture.store, config)

    def test_source_only_mode_is_not_configured(self):
        result = self._workspace().evidence_inputs({"method_id": "handler"})
        self.assertEqual(("NOT_CONFIGURED", "NOT_CONFIGURED"), (result["logs"]["status"], result["sbom"]["status"]))
        self.assertNotIn("buildIdentity", result)

    def test_real_runtime_binding_selects_body_free_log_metadata_and_snapshots_input(self):
        log = self.base / "logs.json"; log.write_text(json.dumps(self._log()))
        workspace = self._workspace(self._config(log=log))
        log.write_text("{")  # The startup identity remains the snapshotted bytes.
        result = workspace.evidence_inputs({"method_id": "handler"})
        self.assertEqual(("MATCHED", 1, "BUILD"), (result["logs"]["status"], result["logs"]["totalMatches"], result["logs"]["scope"]))
        rendered = json.dumps(result)
        self.assertNotIn("must-not-leak", rendered)
        self.assertNotIn("secret", rendered)
        self.assertEqual(result["ref"]["indexSha256"], json.loads(self.fixture.index.read_text())["indexSha256"])

    def test_trace_must_be_observed_for_selected_source_method(self):
        log = self.base / "logs.json"; log.write_text(json.dumps(self._log()))
        self.fixture.store.trace_matches_symbol = lambda *_args: False
        result = self._workspace(self._config(log=log)).evidence_inputs({"method_id": "handler", "trace_id": self.trace_id})
        self.assertEqual(("UNRESOLVED", "TRACE_NOT_OBSERVED_FOR_SELECTION"), (result["logs"]["status"], result["logs"]["reasons"][0]))

    def test_ref_and_artifact_mismatches_fail_closed(self):
        log = self.base / "logs.json"; log.write_text(json.dumps(self._log()))
        bad_ref = {"runId": "other", "indexSha256": json.loads(self.fixture.index.read_text())["indexSha256"]}
        result = self._workspace(self._config(log=log, ref=bad_ref)).evidence_inputs({"method_id": "handler"})
        self.assertEqual("RUNTIME_BINDING_MISMATCH", result["logs"]["reasons"][0])

        artifact = self.base / "artifact-copy.bin"; artifact.write_bytes(self.fixture.artifact.read_bytes())
        source = {"bomFormat": "CycloneDX", "specVersion": "1.6", "components": [{"type": "library", "name": "alpha", "bom-ref": "a"}], "dependencies": []}
        payload = json.dumps(source, separators=(",", ":")).encode()
        imported = import_bytes(payload, declared_binding={"subjects": ["artifact"], "artifactSha256": self.identity["artifactSha256"]}, artifact_path=artifact)
        sbom = self.base / "sbom.json"; sbom.write_text(json.dumps(imported))
        config = self._config(sbom=sbom)
        data = json.loads(config.read_text()); data["bindings"][0]["sbom"]["artifactSha256"] = "0" * 64; config.write_text(json.dumps(data))
        result = self._workspace(config).evidence_inputs({"method_id": "handler"})
        self.assertEqual(("UNRESOLVED", "CONFIGURED_ARTIFACT_MISMATCH"), (result["sbom"]["status"], result["sbom"]["reasons"][0]))

    def test_bad_config_and_symlink_are_rejected_without_echoing_path(self):
        bad = self.base / "bad.json"; bad.write_text('{"schema":"jjamtong.service-evidence-inputs.v1","schema":"x","bindings":[]}')
        with self.assertRaisesRegex(ValueError, "Invalid evidence inputs configuration"):
            self._workspace(bad)
        source = self.base / "target.json"; source.write_text(json.dumps(self._log()))
        link = self.base / "input-link.json"; link.symlink_to(source)
        with self.assertRaisesRegex(ValueError, "Invalid evidence inputs configuration"):
            self._workspace(self._config(log=link))
        linked_dir = self.base / "linked-dir"; linked_dir.symlink_to(self.base)
        relative = "linked-dir/target.json"
        config = self._config(log=source)
        data = json.loads(config.read_text()); data["bindings"][0]["logs"]["input"] = relative; config.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Invalid evidence inputs configuration"):
            self._workspace(config)

    def test_live_workspace_does_not_reload_startup_evidence_config(self):
        log = self.base / "logs.json"; log.write_text(json.dumps(self._log()))
        config = self._config(log=log)
        pointer = self.base / "workspace.json"
        publish_workspace(pointer, generation="one", current=self.base / "snapshot.json", runtime=self.fixture.config)
        live = LiveSourceWorkspace(pointer, self.fixture.store, config)
        config.write_text(json.dumps({"schema": "jjamtong.service-evidence-inputs.v1", "bindings": []}))
        publish_workspace(pointer, generation="two", current=self.base / "snapshot.json", runtime=self.fixture.config)
        self.assertEqual("MATCHED", live.evidence_inputs({"method_id": "handler"})["logs"]["status"])


if __name__ == "__main__":
    unittest.main()
