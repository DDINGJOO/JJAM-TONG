import json
import unittest

from jjamtong.tools.sbom_evidence import import_bytes
from . import test_evidence_inputs


class SbomQueryTest(unittest.TestCase):
    def test_purl_search_uses_importer_identifier_shape_and_never_leaks_raw_fields(self):
        workspace = self._workspace({"bomFormat": "CycloneDX", "specVersion": "1.6",
            "components": [{"type": "library", "name": "neutral", "bom-ref": "separate-id", "version": "1",
                            "purl": "pkg:maven/org.example/needle-only-here@9.9.9"}], "dependencies": []})
        result = workspace.evidence_inputs({"method_id": "handler", "sbom_q": "NEEDLE-ONLY-HERE"})["sbom"]
        self.assertEqual(1, result["componentPage"]["filterCount"])
        self.assertEqual("pkg:maven/org.example/needle-only-here@9.9.9", result["components"][0]["purl"])
        self.assertNotIn("identifiers", result["components"][0])
        malformed = self._workspace({"bomFormat": "CycloneDX", "specVersion": "1.6",
            "components": [{"type": "library", "name": "neutral", "bom-ref": "id", "purl": {"secret": "must-not-leak-purl"}}], "dependencies": []})
        failed = malformed.evidence_inputs({"method_id": "handler"})["sbom"]
        self.assertEqual("UNRESOLVED", failed["status"])
        self.assertNotIn("must-not-leak-purl", json.dumps(failed))

    def setUp(self):
        self.case = test_evidence_inputs.EvidenceInputsWorkspaceTest()
        self.case.setUp()

    def tearDown(self):
        self.case.tearDown()

    def _workspace(self, document):
        imported = import_bytes(json.dumps(document, separators=(",", ":")).encode(),
                                declared_binding={"subjects": ["artifact"], "artifactSha256": self.case.identity["artifactSha256"]},
                                artifact_path=self.case.fixture.artifact)
        path = self.case.base / "query-sbom.json"
        path.write_text(json.dumps(imported))
        return self.case._workspace(self.case._config(sbom=path))

    def test_filtered_component_pages_and_direct_relationship_pages_are_bounded(self):
        components = [{"type": "library", "name": "package-%02d" % index, "version": "1", "bom-ref": "id-%02d" % index}
                      for index in range(25)]
        dependencies = [{"ref": "id-21", "dependsOn": ["id-%02d" % index for index in range(22, 25)]}]
        workspace = self._workspace({"bomFormat": "CycloneDX", "specVersion": "1.6", "components": components, "dependencies": dependencies})
        first = workspace.evidence_inputs({"method_id": "handler", "sbom_q": "package", "sbom_limit": "20"})["sbom"]
        self.assertEqual((25, 25, 20, True), (first["componentCount"], first["componentPage"]["filterCount"], len(first["components"]), first["componentPage"]["hasMore"]))
        second = workspace.evidence_inputs({"method_id": "handler", "sbom_q": "PACKAGE", "sbom_offset": "20", "sbom_limit": "20", "sbom_component_id": "id-21", "sbom_relationship_limit": "2"})["sbom"]
        self.assertEqual(["id-20", "id-21", "id-22", "id-23", "id-24"], [item["id"] for item in second["components"]])
        self.assertEqual((3, 2, True), (second["relationshipPage"]["total"], len(second["relationships"]), second["relationshipPage"]["hasMore"]))
        third = workspace.evidence_inputs({"method_id": "handler", "sbom_component_id": "id-21", "sbom_relationship_offset": "2", "sbom_relationship_limit": "2"})["sbom"]
        self.assertEqual("id-24", third["relationships"][0]["to"])

    def test_duplicate_and_unknown_ids_do_not_claim_unique_component(self):
        document = {"spdxVersion": "SPDX-2.3", "SPDXID": "SPDXRef-DOCUMENT", "name": "x", "documentNamespace": "https://example.invalid/x",
                    "packages": [{"SPDXID": "SPDXRef-DUP", "name": "one"}, {"SPDXID": "SPDXRef-DUP", "name": "two"}],
                    "documentDescribes": ["SPDXRef-DUP"], "relationships": [{"spdxElementId": "SPDXRef-DUP", "relatedSpdxElement": "SPDXRef-MISSING", "relationshipType": "DEPENDS_ON"}]}
        workspace = self._workspace(document)
        duplicate = workspace.evidence_inputs({"method_id": "handler", "sbom_component_id": "SPDXRef-DUP"})["sbom"]
        self.assertEqual(("PARTIAL", "UNRESOLVED", ["SBOM_COMPONENT_ID_AMBIGUOUS"]), (duplicate["status"], duplicate["detail"]["status"], duplicate["detail"]["reasons"]))
        unknown = workspace.evidence_inputs({"method_id": "handler", "sbom_component_id": "SPDXRef-NONE"})["sbom"]
        self.assertEqual(["SBOM_COMPONENT_ID_UNKNOWN"], unknown["detail"]["reasons"])

    def test_spdx_document_describes_and_incoming_relationship_are_direct_only(self):
        document = {"spdxVersion": "SPDX-2.3", "SPDXID": "SPDXRef-DOCUMENT", "name": "x", "documentNamespace": "https://example.invalid/x",
                    "packages": [{"SPDXID": "SPDXRef-A", "name": "a"}, {"SPDXID": "SPDXRef-B", "name": "b"}],
                    "documentDescribes": ["SPDXRef-A"], "relationships": [{"spdxElementId": "SPDXRef-A", "relatedSpdxElement": "SPDXRef-B", "relationshipType": "DEPENDS_ON"}]}
        workspace = self._workspace(document)
        outgoing = workspace.evidence_inputs({"method_id": "handler", "sbom_component_id": "SPDXRef-A"})["sbom"]
        self.assertEqual({("SPDXRef-DOCUMENT", "SPDXRef-A", "DESCRIBES"), ("SPDXRef-A", "SPDXRef-B", "DEPENDS_ON")},
                         {(edge["from"], edge["to"], edge["relationship"]) for edge in outgoing["relationships"]})
        incoming = workspace.evidence_inputs({"method_id": "handler", "sbom_component_id": "SPDXRef-B"})["sbom"]
        self.assertEqual([("SPDXRef-A", "SPDXRef-B", "DEPENDS_ON")],
                         [(edge["from"], edge["to"], edge["relationship"]) for edge in incoming["relationships"]])

    def test_invalid_bounds_and_trace_selection_do_not_leak_sbom_parameters(self):
        workspace = self._workspace({"bomFormat": "CycloneDX", "specVersion": "1.6", "components": [{"type": "library", "name": "safe", "bom-ref": "safe"}], "dependencies": []})
        for params in ({"sbom_limit": "101"}, {"sbom_offset": "-1"}, {"sbom_relationship_limit": "0"}):
            with self.subTest(params=params):
                with self.assertRaisesRegex(ValueError, "Invalid bounded integer"):
                    workspace.evidence_inputs({"method_id": "handler", **params})
        result = workspace.evidence_inputs({"method_id": "handler", "trace_id": self.case.trace_id, "sbom_q": "safe", "sbom_limit": "1"})
        self.assertIn(result["logs"]["status"], {"NOT_CONFIGURED", "UNRESOLVED", "MATCHED", "PARTIAL"})
        self.assertNotIn("sbom_q", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
