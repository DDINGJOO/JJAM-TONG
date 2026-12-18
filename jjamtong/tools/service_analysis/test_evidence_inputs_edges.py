"""Consumer boundary regressions using real source/build verification."""
import json
import unittest
import threading
import urllib.request

from jjamtong.tools.sbom_evidence import import_bytes
from . import test_evidence_inputs


class EvidenceInputsEdgesTest(unittest.TestCase):
    def setUp(self):
        self.case = test_evidence_inputs.EvidenceInputsWorkspaceTest()
        self.case.setUp()

    def tearDown(self):
        self.case.tearDown()

    def _logs(self, document=None):
        path = self.case.base / "edge-logs.json"
        path.write_text(json.dumps(document if document is not None else self.case._log()))
        return self.case._config(log=path)

    def _sbom(self):
        raw = json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6",
                          "components": [{"type": "library", "name": "unrelated-package", "bom-ref": "component-7"}],
                          "dependencies": []}).encode()
        return import_bytes(raw, declared_binding={"subjects": ["artifact-7"], "artifactSha256": self.case.identity["artifactSha256"]},
                            artifact_path=self.case.fixture.artifact)

    def test_explicit_log_tenant_cannot_cross_selected_runtime_scope(self):
        config = self._logs()
        value = json.loads(config.read_text())
        value["bindings"][0]["logs"]["tenant"] = "unrelated-tenant"
        config.write_text(json.dumps(value))
        result = self.case._workspace(config).evidence_inputs({"method_id": "handler"})["logs"]
        self.assertEqual("UNRESOLVED", result["status"])
        self.assertIn("COLLECTION_SCOPE_MISMATCH", result["reasons"])
        self.assertEqual([], result["items"])

    def test_sbom_optional_component_field_cannot_emit_nested_unknown_data(self):
        imported = self._sbom()
        imported["components"][0]["version"] = {"unknownPrivateField": "NESTED_SENTINEL_MUST_NOT_LEAK"}
        path = self.case.base / "edge-sbom.json"
        path.write_text(json.dumps(imported))
        result = self.case._workspace(self.case._config(sbom=path)).evidence_inputs({"method_id": "handler"})["sbom"]
        self.assertEqual("UNRESOLVED", result["status"])
        self.assertNotIn("NESTED_SENTINEL_MUST_NOT_LEAK", json.dumps(result))
        self.assertEqual([], result["components"])

    def test_log_partial_state_and_exact_resource_selectors_survive_adapter(self):
        document = self.case._log()
        document["resourceLogs"][0]["scopeLogs"][0]["logRecords"].append({"severityNumber": "invalid"})
        result = self.case._workspace(self._logs(document)).evidence_inputs({"method_id": "handler"})["logs"]
        self.assertEqual(("PARTIAL", "PARTIAL", 1), (result["status"], result["normalizationStatus"], result["totalMatches"]))
        for key, value, reason in (("jjamtong.module", "elsewhere", "BUILD_IDENTITY_MISMATCH"),
                                   ("jjamtong.config.sha256", "d" * 64, "TELEMETRY_CONFIG_MISMATCH")):
            with self.subTest(key=key):
                document = self.case._log()
                for attribute in document["resourceLogs"][0]["resource"]["attributes"]:
                    if attribute["key"] == key:
                        attribute["value"]["stringValue"] = value
                result = self.case._workspace(self._logs(document)).evidence_inputs({"method_id": "handler"})["logs"]
                self.assertEqual("UNRESOLVED", result["status"])
                self.assertIn(reason, result["reasons"])
                self.assertEqual([], result["items"])

    def test_sbom_provenance_and_partial_records_remain_controlled(self):
        imported = self._sbom()
        imported["artifactBinding"]["artifactByteVerification"]["internalPath"] = "PATH_SENTINEL_MUST_NOT_LEAK"
        path = self.case.base / "edge-sbom.json"
        path.write_text(json.dumps(imported))
        result = self.case._workspace(self.case._config(sbom=path)).evidence_inputs({"method_id": "handler"})["sbom"]
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(1, result["componentCount"])
        self.assertNotIn("PATH_SENTINEL_MUST_NOT_LEAK", json.dumps(result))
        self.assertEqual("BUILD", result["scope"])

    def test_deep_json_inputs_return_observable_unresolved_over_http(self):
        from jjamtong.tools.evidence_web.server import WorkspaceServer
        config = self._logs()
        path = self.case.base / "edge-logs.json"
        path.write_text("[" * 2000 + "0" + "]" * 2000)
        workspace = self.case._workspace(config)
        with WorkspaceServer(workspace, 0, routes={"/api/service/evidence-inputs": "evidence_inputs"}) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/service/evidence-inputs?method_id=handler", timeout=5) as response:
                    data = json.load(response)
                self.assertEqual("UNRESOLVED", data["logs"]["status"])
                self.assertIn("EVIDENCE_INPUT_MALFORMED", data["logs"]["reasons"])
                self.assertNotIn(str(path), json.dumps(data))
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_deep_global_config_is_generic_error(self):
        path = self.case.base / "deep-config.json"
        path.write_text("[" * 2000 + "0" + "]" * 2000)
        with self.assertRaisesRegex(ValueError, "Invalid evidence inputs configuration"):
            self.case._workspace(path)


if __name__ == "__main__":
    unittest.main()
