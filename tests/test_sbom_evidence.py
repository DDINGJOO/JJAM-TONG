from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.sbom_evidence.importer import MAX_INPUT_BYTES, MAX_RECORDS, import_bytes


def raw(value: dict) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


class SbomEvidenceTests(unittest.TestCase):
    def cyclonedx(self) -> dict:
        return {"bomFormat": "CycloneDX", "specVersion": "1.6", "serialNumber": "urn:uuid:123",
                "metadata": {"timestamp": "2026-11-18T00:00:00Z", "tools": [{"vendor": "synthetic", "name": "maker"}]},
                "components": [{"type": "library", "name": "alpha", "version": "1", "bom-ref": "a", "purl": "pkg:maven/x/a@1", "licenses": [{"license": {"id": "MIT"}}]},
                               {"type": "library", "name": "beta", "version": "2", "bom-ref": "b", "hashes": [{"alg": "SHA-256", "content": "claimed"}]}],
                "dependencies": [{"ref": "a", "dependsOn": ["b"]}, {"ref": "b", "dependsOn": []}]}

    def spdx(self) -> dict:
        return {"spdxVersion": "SPDX-2.3", "SPDXID": "SPDXRef-DOCUMENT", "name": "different-layout", "documentNamespace": "https://example.invalid/other",
                "creationInfo": {"created": "2026-11-18T00:00:00Z", "creators": ["Tool: synthetic"]},
                "packages": [{"name": "unrelated", "SPDXID": "SPDXRef-one", "versionInfo": "9", "licenseDeclared": "NOASSERTION", "checksums": [{"algorithm": "SHA256", "checksumValue": "claim"}]},
                             {"name": "second", "SPDXID": "SPDXRef-two"}],
                "relationships": [{"spdxElementId": "SPDXRef-one", "relationshipType": "DEPENDS_ON", "relatedSpdxElement": "SPDXRef-two"}]}

    def test_cyclonedx_normalizes_claims_provenance_and_edges(self):
        payload = raw(self.cyclonedx())
        result = import_bytes(payload)
        self.assertEqual("ACCEPTED", result["status"])
        self.assertEqual(hashlib.sha256(payload).hexdigest(), result["provenance"]["inputSha256"])
        self.assertEqual("CycloneDX 1.6", result["provenance"]["sourceSchema"])
        self.assertEqual("MIT", result["components"][0]["licenses"][0]["license"]["id"])
        self.assertEqual("resolved", result["relationships"][0]["state"])
        self.assertEqual("UNKNOWN", result["securityAssessment"]["status"])

    def test_spdx_unrelated_ids_and_layout_are_not_recognized_as_fixture(self):
        result = import_bytes(raw(self.spdx()))
        self.assertEqual("SPDX", result["source"]["format"])
        self.assertEqual("different-layout", result["source"]["identity"]["name"])
        self.assertEqual(["SPDXRef-one", "SPDXRef-two"], [x["id"] for x in result["components"]])
        self.assertEqual("DEPENDS_ON", result["relationships"][0]["relationship"])

    def test_duplicate_and_dangling_references_remain_non_success(self):
        bom = self.cyclonedx()
        bom["components"].append({"type": "library", "name": "copy", "bom-ref": "a"})
        bom["dependencies"] = [{"ref": "a", "dependsOn": ["b"]}, {"ref": "b", "dependsOn": ["missing"]}]
        result = import_bytes(raw(bom))
        self.assertEqual("PARTIAL", result["status"])
        self.assertIn("duplicate-reference", [x["identityState"] for x in result["components"]])
        self.assertEqual("ambiguous-reference", result["relationships"][0]["state"])
        self.assertEqual("dangling-reference", result["relationships"][1]["state"])

    def test_missing_component_graph_and_nested_components_are_explicit_boundary(self):
        bom = self.cyclonedx()
        bom["dependencies"] = []
        bom["components"][0]["components"] = [{"type": "library", "name": "nested"}]
        result = import_bytes(raw(bom))
        self.assertEqual("PARTIAL", result["status"])
        self.assertTrue(any("nested" in item for item in result["limitations"]))
        self.assertTrue(any("opaque" in item for item in result["limitations"]))

    def test_supplied_unsupported_cyclonedx_claims_are_retained_and_partial(self):
        bom = self.cyclonedx()
        bom["metadata"]["component"] = {"type": "application", "name": "root-service", "bom-ref": "root"}
        bom["services"] = [{"name": "provided-service", "bom-ref": "service-ref"}]
        bom["compositions"] = [{"aggregate": "incomplete", "assemblies": ["a"]}]
        bom["components"][0]["components"] = [{"type": "library", "name": "nested", "bom-ref": "nested-ref"}]
        bom["dependencies"][0]["provides"] = ["service-ref"]
        result = import_bytes(raw(bom))
        claims = {item["field"]: item for item in result["source"]["unimplementedClaims"]}
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual("incomplete", claims["compositions[0]"]["value"]["aggregate"])
        self.assertEqual(["service-ref"], claims["dependencies[0].provides"]["value"])
        self.assertIn("metadata.component", claims)
        self.assertIn("services", claims)
        self.assertIn("components[0].components", claims)

    def test_unsupported_cyclonedx_definitions_participate_in_identity_only(self):
        bom = self.cyclonedx()
        bom["metadata"]["component"] = {"type": "application", "name": "release", "bom-ref": "a"}
        bom["metadata"]["tools"] = {"services": [{"name": "builder", "bom-ref": "builder-only"}]}
        bom["components"].extend([
            {"type": "library", "name": "codec", "bom-ref": "codec"},
            {"type": "library", "name": "network", "bom-ref": "network"},
        ])
        bom["components"][0]["components"] = [{"type": "library", "name": "child", "bom-ref": "child-only"}]
        bom["services"] = [{"name": "outer", "services": [{"name": "inner", "bom-ref": "codec"}]}]
        bom["compositions"] = [{"aggregate": "incomplete", "bom-ref": "composition-only"}]
        bom["metadata"]["unrecognized-extension"] = {"bom-ref": "network"}
        bom["dependencies"] = [
            {"ref": "a", "dependsOn": []},
            {"ref": "b", "dependsOn": ["a", "codec", "child-only", "composition-only", "builder-only", "network"]},
            {"ref": "codec", "dependsOn": []},
            {"ref": "network", "dependsOn": []},
        ]
        result = import_bytes(raw(bom))
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(
            {"a": "duplicate-reference", "b": "resolved", "codec": "duplicate-reference", "network": "resolved"},
            {item["id"]: item["identityState"] for item in result["components"]},
        )
        self.assertEqual(
            {"a": "ambiguous-reference", "codec": "ambiguous-reference", "child-only": "dangling-reference",
             "composition-only": "dangling-reference", "builder-only": "dangling-reference", "network": "resolved"},
            {edge["to"]: edge["state"] for edge in result["relationships"]},
        )

    def test_unsupported_spdx_definitions_participate_in_identity_only(self):
        bom = self.spdx()
        bom["packages"].append({"SPDXID": "SPDXRef-other", "name": "frame-index"})
        bom["files"] = [
            {"SPDXID": "SPDXRef-two", "fileName": "./src/table.txt"},
            {"SPDXID": "SPDXRef-foreign-file", "fileName": "./distribution/meta.txt"},
        ]
        bom["snippets"] = [
            {"SPDXID": "SPDXRef-other", "snippetFromFile": "SPDXRef-foreign-file"},
            {"SPDXID": "SPDXRef-subsection", "snippetFromFile": "SPDXRef-foreign-file"},
        ]
        bom["packages"].append({"SPDXID": "SPDXRef-clear", "name": "end-buffer"})
        bom["creationInfo"]["unrecognized-extension"] = {"SPDXID": "SPDXRef-clear"}
        bom["relationships"].extend([
            {"spdxElementId": "SPDXRef-one", "relationshipType": "DEPENDS_ON", "relatedSpdxElement": target}
            for target in ("SPDXRef-other", "SPDXRef-foreign-file", "SPDXRef-subsection", "SPDXRef-clear")
        ])
        result = import_bytes(raw(bom))
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(
            {"SPDXRef-one": "resolved", "SPDXRef-two": "duplicate-reference",
             "SPDXRef-other": "duplicate-reference", "SPDXRef-clear": "resolved"},
            {item["id"]: item["identityState"] for item in result["components"]},
        )
        self.assertEqual(
            {"SPDXRef-two": "ambiguous-reference", "SPDXRef-other": "ambiguous-reference",
             "SPDXRef-foreign-file": "dangling-reference", "SPDXRef-subsection": "dangling-reference",
             "SPDXRef-clear": "resolved"},
            {edge["to"]: edge["state"] for edge in result["relationships"]},
        )
        bom["files"].pop(0)
        bom["snippets"].pop(0)
        bom["relationships"] = bom["relationships"][:2] + bom["relationships"][-1:]
        unique_unsupported = import_bytes(raw(bom))
        self.assertEqual("PARTIAL", unique_unsupported["status"])
        self.assertTrue(all(edge["state"] == "resolved" for edge in unique_unsupported["relationships"]))
        for field in ("files", "snippets"):
            self.assertTrue(any(field in reason for reason in unique_unsupported["limitations"]))

    def test_document_revision_provenance_and_describes_are_explicit(self):
        cdx = self.cyclonedx()
        cdx.pop("version", None)
        cdx["metadata"].pop("tools")
        cdx["metadata"].pop("timestamp")
        defaulted = import_bytes(raw(cdx))
        self.assertEqual({"value": 1, "provenance": "CycloneDX schema default"}, defaulted["source"]["documentRevision"])
        self.assertEqual("UNKNOWN", defaulted["source"]["generator"]["status"])
        self.assertEqual("PARTIAL", defaulted["status"])
        explicit = self.cyclonedx()
        explicit["version"] = 7
        self.assertEqual({"value": 7, "provenance": "CycloneDX source.version"}, import_bytes(raw(explicit))["source"]["documentRevision"])

        spdx = self.spdx()
        spdx["documentDescribes"] = ["SPDXRef-one"]
        described = import_bytes(raw(spdx))
        self.assertEqual(["SPDXRef-one"], described["source"]["documentDescribes"])
        self.assertIn({"from": "SPDXRef-DOCUMENT", "to": "SPDXRef-one", "relationship": "DESCRIBES", "state": "resolved"}, described["relationships"])
        spdx["creationInfo"].pop("created")
        missing_created = import_bytes(raw(spdx))
        self.assertEqual("UNKNOWN", missing_created["source"]["created"]["status"])
        self.assertEqual("PARTIAL", missing_created["status"])
        spdx.pop("creationInfo")
        missing_producer = import_bytes(raw(spdx))
        self.assertEqual("UNKNOWN", missing_producer["source"]["generator"]["status"])

    def test_spdx_package_reusing_document_identity_makes_its_edges_ambiguous(self):
        bom = self.spdx()
        document_id = bom["SPDXID"]
        bom["documentDescribes"] = ["SPDXRef-one"]
        bom["relationships"].extend([
            {"spdxElementId": document_id, "relatedSpdxElement": "SPDXRef-one", "relationshipType": "DEPENDS_ON"},
            {"spdxElementId": "SPDXRef-two", "relatedSpdxElement": document_id, "relationshipType": "DEPENDS_ON"},
        ])
        separate_package = {"SPDXID": "SPDXRef-release.8", "name": "inventory-producer"}
        bom["packages"].append(separate_package)
        unambiguous = import_bytes(raw(bom))
        self.assertEqual("ACCEPTED", unambiguous["status"])
        self.assertTrue(all(edge["state"] == "resolved" for edge in unambiguous["relationships"]))

        separate_package["SPDXID"] = document_id
        ambiguous = import_bytes(raw(bom))
        self.assertEqual(document_id, ambiguous["source"]["identity"]["id"])
        self.assertEqual("PARTIAL", ambiguous["status"])
        self.assertEqual("duplicate-reference", ambiguous["components"][-1]["identityState"])
        self.assertIn("SPDX package ID reuses the document ID", ambiguous["limitations"])
        self.assertEqual(
            ["resolved", "ambiguous-reference", "ambiguous-reference", "ambiguous-reference"],
            [edge["state"] for edge in ambiguous["relationships"]],
        )

    def test_malformed_relationship_endpoints_fail_closed_without_cli_traceback(self):
        cases = []
        cdx = self.cyclonedx()
        cdx["dependencies"] = [{"ref": "a", "dependsOn": [{"private": "must-not-echo"}]}]
        cases.append(cdx)
        spdx = self.spdx()
        spdx["relationships"] = [{"spdxElementId": [], "relationshipType": "DEPENDS_ON", "relatedSpdxElement": "SPDXRef-two"}]
        cases.append(spdx)
        for bom in cases:
            with self.subTest(bom=bom.get("bomFormat", "SPDX")):
                with self.assertRaises(ValueError):
                    import_bytes(raw(bom))
        whitespace = self.cyclonedx()
        whitespace["dependencies"] = [{"ref": "a", "dependsOn": ["  "]}]
        with self.assertRaises(ValueError):
            import_bytes(raw(whitespace))
        spdx_whitespace = self.spdx()
        spdx_whitespace["relationships"][0]["relatedSpdxElement"] = "\t"
        with self.assertRaises(ValueError):
            import_bytes(raw(spdx_whitespace))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "bad-edge.json"
            source.write_bytes(raw(cases[0]))
            completed = subprocess.run([sys.executable, "-m", "tools.sbom_evidence", "--input", str(source)], cwd=Path(__file__).parents[1], capture_output=True, text=True)
        self.assertEqual(2, completed.returncode)
        self.assertNotIn("Traceback", completed.stderr)
        self.assertNotIn("must-not-echo", completed.stderr)
        self.assertIn('"status": "ERROR"', completed.stderr)

    def test_record_cap_accepts_a_complete_bounded_graph(self):
        count = MAX_RECORDS // 2
        components = [{"type": "library", "name": f"component-{index}", "bom-ref": f"ref-{index}"} for index in range(count)]
        dependencies = [{"ref": f"ref-{index}", "dependsOn": [f"ref-{index}"]} for index in range(count)]
        bom = {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
               "metadata": {"timestamp": "2026-11-18T00:00:00Z", "tools": [{"name": "bounded-test"}]},
               "components": components, "dependencies": dependencies}
        result = import_bytes(raw(bom))
        self.assertEqual("ACCEPTED", result["status"])
        self.assertEqual({"components": count, "relationships": count}, result["counts"])

    def test_multi_subject_binding_and_byte_verification_are_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "program.bin"
            artifact.write_bytes(b"actual artifact")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            bom = self.cyclonedx()
            result = import_bytes(raw(bom), declared_binding={"artifactSha256": digest, "subjects": ["one", "two"], "javaV1": {"build": "declared"}}, artifact_path=artifact)
            mismatch = import_bytes(raw(bom), declared_binding={"artifactSha256": "0" * 64}, artifact_path=artifact)
        self.assertEqual("VERIFIED", result["artifactBinding"]["artifactByteVerification"]["status"])
        self.assertEqual("UNKNOWN", result["artifactBinding"]["artifactLink"]["status"])
        self.assertEqual("DECLARED", result["artifactBinding"]["javaV1Compatibility"]["status"])
        self.assertIn("not SBOM truth", result["artifactBinding"]["artifactByteVerification"]["reason"])
        self.assertEqual("MISMATCH", mismatch["artifactBinding"]["artifactByteVerification"]["status"])

    def test_blank_single_subject_stays_declared_but_never_becomes_an_artifact_link(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "verified.bin"
            artifact.write_bytes(b"verified artifact bytes")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            for bom in (self.cyclonedx(), self.spdx()):
                with self.subTest(format=bom.get("bomFormat", bom.get("spdxVersion"))):
                    imported = import_bytes(
                        raw(bom),
                        declared_binding={"subjects": ["  "], "artifactSha256": digest},
                        artifact_path=artifact,
                    )
                    binding = imported["artifactBinding"]
                    self.assertEqual({"subjects": ["  "], "artifactSha256": digest}, binding["declared"])
                    self.assertEqual("VERIFIED", binding["artifactByteVerification"]["status"])
                    self.assertEqual("UNKNOWN", binding["artifactLink"]["status"])
                    self.assertIn("blank", binding["artifactLink"]["reason"])

    def test_cli_rejects_duplicate_artifact_binding_members(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "document.json"
            source.write_bytes(raw(self.cyclonedx()))
            output = root / "existing.json"
            output.write_bytes(b"existing output")
            for binding in (
                '{"subjects":["  "],"subjects":["fixture-subject"]}',
                '{"subjects":["fixture-subject"],"subjects":["  "]}',
            ):
                completed = subprocess.run(
                    [sys.executable, "-m", "tools.sbom_evidence", "--input", str(source),
                     "--output", str(output), "--binding-json", binding],
                    cwd=Path(__file__).parents[1], capture_output=True, text=True,
                )
                with self.subTest(binding=binding):
                    self.assertEqual(2, completed.returncode)
                    self.assertEqual("", completed.stdout)
                    self.assertEqual({"status": "ERROR", "message": "duplicate JSON key"}, json.loads(completed.stderr))
                    self.assertEqual(b"existing output", output.read_bytes())

    def test_malformed_types_budgets_and_versions_fail_closed(self):
        with self.assertRaises(ValueError):
            import_bytes(b'{"bomFormat":"CycloneDX","bomFormat":"CycloneDX"}')
        with self.assertRaises(ValueError):
            import_bytes(raw({"bomFormat": "CycloneDX", "specVersion": "1.6", "components": {}}))
        with self.assertRaises(NotImplementedError):
            import_bytes(raw({"bomFormat": "CycloneDX", "specVersion": "1.5"}))
        with self.assertRaises(NotImplementedError):
            import_bytes(raw({"spdxVersion": "SPDX-2.2"}))
        with self.assertRaises(ValueError):
            import_bytes(b" " * (MAX_INPUT_BYTES + 1))

    def test_cli_replay_is_deterministic_and_failure_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output, bad = root / "input.json", root / "result.json", root / "bad.json"
            source.write_bytes(raw(self.spdx()))
            command = [sys.executable, "-m", "tools.sbom_evidence", "--input", str(source), "--output", str(output)]
            first = subprocess.run(command, cwd=Path(__file__).parents[1], capture_output=True, text=True)
            self.assertEqual(0, first.returncode, first.stderr)
            first_bytes = output.read_bytes()
            second = subprocess.run(command, cwd=Path(__file__).parents[1], capture_output=True, text=True)
            self.assertEqual(0, second.returncode, second.stderr)
            self.assertEqual(first_bytes, output.read_bytes())
            bad.write_text("{")
            failed = subprocess.run([sys.executable, "-m", "tools.sbom_evidence", "--input", str(bad), "--output", str(output)], cwd=Path(__file__).parents[1], capture_output=True, text=True)
            self.assertEqual(2, failed.returncode)
            self.assertEqual(first_bytes, output.read_bytes())


if __name__ == "__main__":
    unittest.main()
