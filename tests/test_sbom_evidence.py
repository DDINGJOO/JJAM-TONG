from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from jjamtong.tools.sbom_evidence import select_evidence
from jjamtong.tools.sbom_evidence.importer import MAX_INPUT_BYTES, MAX_RECORDS, import_bytes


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
            completed = subprocess.run([sys.executable, "-m", "jjamtong.tools.sbom_evidence", "--input", str(source)], cwd=Path(__file__).parents[1], capture_output=True, text=True)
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
                    self.assertEqual(
                        "UNRESOLVED",
                        select_evidence(
                            imported,
                            document_sha256=imported["provenance"]["inputSha256"],
                            artifact_sha256=digest,
                        )["status"],
                    )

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
                    [sys.executable, "-m", "jjamtong.tools.sbom_evidence", "--input", str(source),
                     "--output", str(output), "--binding-json", binding],
                    cwd=Path(__file__).parents[1], capture_output=True, text=True,
                )
                with self.subTest(binding=binding):
                    self.assertEqual(2, completed.returncode)
                    self.assertEqual("", completed.stdout)
                    self.assertEqual({"status": "ERROR", "message": "duplicate JSON key"}, json.loads(completed.stderr))
                    self.assertEqual(b"existing output", output.read_bytes())

    def test_public_consumer_selects_only_exact_document_and_verified_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cdx_artifact, spdx_artifact = root / "first.bin", root / "second.bin"
            cdx_artifact.write_bytes(b"same component name, first artifact")
            spdx_artifact.write_bytes(b"same component name, second artifact")
            cdx_digest = hashlib.sha256(cdx_artifact.read_bytes()).hexdigest()
            spdx_digest = hashlib.sha256(spdx_artifact.read_bytes()).hexdigest()
            cdx = self.cyclonedx()
            spdx = self.spdx()
            spdx["packages"][0]["name"] = "alpha"
            cdx_record = import_bytes(raw(cdx), declared_binding={"subjects": ["arbitrary-bound-subject"], "artifactSha256": cdx_digest}, artifact_path=cdx_artifact)
            spdx_record = import_bytes(raw(spdx), declared_binding={"subjects": ["other-layout-subject"], "artifactSha256": spdx_digest}, artifact_path=spdx_artifact)

        selected = select_evidence(cdx_record, document_sha256=cdx_record["provenance"]["inputSha256"], artifact_sha256=cdx_digest)
        self.assertEqual("MATCHED", selected["status"])
        self.assertEqual(cdx_digest, selected["provenance"]["artifactSha256"])
        self.assertEqual(cdx_record["provenance"]["inputSha256"], selected["provenance"]["documentSha256"])
        self.assertEqual("alpha", selected["components"][0]["name"])
        self.assertEqual("resolved", selected["relationships"][0]["state"])
        self.assertEqual("UNRESOLVED", select_evidence(cdx_record, document_sha256=spdx_record["provenance"]["inputSha256"], artifact_sha256=cdx_digest)["status"])
        self.assertEqual("UNRESOLVED", select_evidence(cdx_record, document_sha256=cdx_record["provenance"]["inputSha256"], artifact_sha256=spdx_digest)["status"])

    def test_public_consumer_keeps_partial_and_declared_only_or_malformed_records_non_successful(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "artifact.bin"
            artifact.write_bytes(b"selected bytes")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            partial_bom = self.cyclonedx()
            partial_bom["dependencies"] = [{"ref": "a", "dependsOn": ["b", "b", "missing"]}, {"ref": "b", "dependsOn": []}]
            partial = import_bytes(raw(partial_bom), declared_binding={"subjects": ["generic-artifact"], "artifactSha256": digest}, artifact_path=artifact)
            declared_only = import_bytes(raw(self.spdx()), declared_binding={"subjects": ["generic-artifact"], "artifactSha256": digest})
        selected = select_evidence(partial, document_sha256=partial["provenance"]["inputSha256"], artifact_sha256=digest)
        self.assertEqual("PARTIAL", selected["status"])
        self.assertIn("dangling-reference", [item["state"] for item in selected["relationships"]])
        self.assertIn("duplicate-claim", [item["state"] for item in selected["relationships"]])
        self.assertEqual("UNRESOLVED", select_evidence(declared_only, document_sha256=declared_only["provenance"]["inputSha256"], artifact_sha256=digest)["status"])
        malformed = dict(partial)
        malformed["relationships"] = [{"from": "a", "to": "b", "relationship": "DEPENDS_ON"}]
        self.assertEqual("UNRESOLVED", select_evidence(malformed, document_sha256=partial["provenance"]["inputSha256"], artifact_sha256=digest)["status"])
        self.assertEqual("UNRESOLVED", select_evidence(partial, document_sha256="bad", artifact_sha256=digest)["status"])

    def test_public_consumer_rejects_non_unique_binding_and_java_compatibility_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "artifact.bin"
            artifact.write_bytes(b"selected bytes")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            record = import_bytes(raw(self.cyclonedx()), declared_binding={"subjects": ["one", "two"], "artifactSha256": digest, "javaV1": {"build": "optional"}}, artifact_path=artifact)
        self.assertEqual("UNRESOLVED", select_evidence(record, document_sha256=record["provenance"]["inputSha256"], artifact_sha256=digest)["status"])

    def test_public_consumer_rejects_blank_subject_and_malformed_metadata(self):
        import copy
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "generic.bin"
            artifact.write_bytes(b"subject-and-shape-boundary")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            record = import_bytes(raw(self.cyclonedx()), declared_binding={"subjects": ["subject-any"], "artifactSha256": digest}, artifact_path=artifact)
            blank = import_bytes(raw(self.cyclonedx()), declared_binding={"subjects": ["  "], "artifactSha256": digest}, artifact_path=artifact)
        selector = {"document_sha256": record["provenance"]["inputSha256"], "artifact_sha256": digest}
        self.assertEqual("UNRESOLVED", select_evidence(blank, **selector)["status"])
        for path in (("source", "format"), ("source", "specVersion"), ("status",), ("components", 0, "identityState"), ("relationships", 0, "state")):
            for value in ([], {}, None, True):
                with self.subTest(path=path, value=value):
                    malformed = copy.deepcopy(record)
                    target = malformed
                    for key in path[:-1]:
                        target = target[key]
                    target[path[-1]] = value
                    self.assertEqual("UNRESOLVED", select_evidence(malformed, **selector)["status"])
        for value in ({"not": "a list"}, [4], [None], "a string", None):
            with self.subTest(limitations=value):
                malformed = copy.deepcopy(record)
                malformed.update(status="PARTIAL", limitations=value)
                self.assertEqual("UNRESOLVED", select_evidence(malformed, **selector)["status"])

    def test_public_consumer_requires_unambiguous_subject_from_each_producer(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "local-release.bin"
            artifact.write_bytes(b"byte identity for an unrelated release")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            for bom in (self.cyclonedx(), self.spdx()):
                payload = raw(bom)
                selector = {"document_sha256": hashlib.sha256(payload).hexdigest(), "artifact_sha256": digest}
                for subjects, link_status, result_status in (
                    ([" \t "], "UNKNOWN", "UNRESOLVED"),
                    (["  release subject  "], "DECLARED", "MATCHED"),
                    (None, "UNKNOWN", "UNRESOLVED"),
                    (["release subject", "second subject"], "UNKNOWN", "UNRESOLVED"),
                ):
                    binding = {"artifactSha256": digest}
                    if subjects is not None:
                        binding["subjects"] = subjects
                    with self.subTest(schema=bom.get("bomFormat", bom.get("spdxVersion")), subjects=subjects):
                        record = import_bytes(payload, declared_binding=binding, artifact_path=artifact)
                        artifact_binding = record["artifactBinding"]
                        self.assertEqual(binding, artifact_binding["declared"])
                        self.assertEqual("VERIFIED", artifact_binding["artifactByteVerification"]["status"])
                        self.assertEqual(link_status, artifact_binding["artifactLink"]["status"])
                        selected = select_evidence(record, **selector)
                        self.assertEqual(result_status, selected["status"])
                        if result_status == "MATCHED":
                            self.assertEqual(subjects[0], selected["provenance"]["artifactSubject"])
                legacy = import_bytes(payload, declared_binding={"subjects": ["  "], "artifactSha256": digest}, artifact_path=artifact)
                legacy["artifactBinding"]["artifactLink"] = {"status": "DECLARED", "subject": "  "}
                self.assertEqual("UNRESOLVED", select_evidence(legacy, **selector)["status"])

    def test_public_consumer_preserves_partial_inventory_identity_from_each_producer(self):
        cdx = self.cyclonedx()
        cdx["metadata"]["component"] = {"type": "application", "name": "root", "bom-ref": "b"}
        cdx["services"] = [{"name": "upstream", "bom-ref": "service-only"}]
        cdx["dependencies"][0]["dependsOn"].append("service-only")
        spdx = self.spdx()
        spdx["files"] = [
            {"SPDXID": "SPDXRef-two", "fileName": "./src/format.txt"},
            {"SPDXID": "SPDXRef-file-only", "fileName": "./metadata/extent.txt"},
        ]
        spdx["relationships"].append(
            {"spdxElementId": "SPDXRef-one", "relationshipType": "DEPENDS_ON", "relatedSpdxElement": "SPDXRef-file-only"},
        )
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "partial-evidence.bin"
            artifact.write_bytes(b"same local bytes despite graph ambiguity")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            for bom in (cdx, spdx):
                payload = raw(bom)
                with self.subTest(schema=bom.get("bomFormat", bom.get("spdxVersion"))):
                    record = import_bytes(payload, declared_binding={"subjects": ["release subject"], "artifactSha256": digest}, artifact_path=artifact)
                    selected = select_evidence(record, document_sha256=hashlib.sha256(payload).hexdigest(), artifact_sha256=digest)
                    self.assertEqual("PARTIAL", selected["status"])
                    self.assertEqual(record["limitations"], selected["reasons"])
                    self.assertEqual(record["components"], selected["components"])
                    self.assertEqual(record["relationships"], selected["relationships"])
                    self.assertEqual(["resolved", "duplicate-reference"], [item["identityState"] for item in selected["components"]])
                    self.assertEqual(["ambiguous-reference", "dangling-reference"], [item["state"] for item in selected["relationships"]])

    def test_public_consumer_rejects_accepted_status_that_contradicts_unknown_source_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "manifest-origin.bin"
            artifact.write_bytes(b"unchanged artifact with separate origin metadata")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            cases = (
                (self.cyclonedx, "metadata", (("tools", "generator"), ("timestamp", "created"))),
                (self.spdx, "creationInfo", (("creators", "generator"), ("created", "created"))),
            )
            for make_bom, block, fields in cases:
                for omitted, claim in fields:
                    with self.subTest(schema=block, missing=omitted):
                        bom = make_bom()
                        del bom[block][omitted]
                        payload = raw(bom)
                        record = import_bytes(payload, declared_binding={"subjects": ["bound release"], "artifactSha256": digest}, artifact_path=artifact)
                        selector = {"document_sha256": hashlib.sha256(payload).hexdigest(), "artifact_sha256": digest}
                        self.assertEqual("UNKNOWN", record["source"][claim]["status"])
                        self.assertTrue(all(component["identityState"] == "resolved" for component in record["components"]))
                        self.assertTrue(all(edge["state"] == "resolved" for edge in record["relationships"]))
                        selected = select_evidence(record, **selector)
                        self.assertEqual("PARTIAL", selected["status"])
                        self.assertIn(record["source"][claim]["reason"], selected["reasons"])

                        promoted = dict(record, status="ACCEPTED")
                        rejected = select_evidence(promoted, **selector)
                        self.assertEqual("UNRESOLVED", rejected["status"])
                        self.assertIn("unknown source metadata", rejected["reasons"][0])

                        malformed_source = dict(record["source"], **{claim: {"status": "DECLARED"}})
                        malformed = dict(promoted, source=malformed_source)
                        self.assertEqual("UNRESOLVED", select_evidence(malformed, **selector)["status"])

    def test_public_consumer_rejects_status_only_promotion_of_incomplete_source_records(self):
        cdx = self.cyclonedx()
        spdx = self.spdx()
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "inventory-release.bin"
            artifact.write_bytes(b"same artifact bytes for clean and incomplete source documents")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            binding = {"subjects": ["synthetic release"], "artifactSha256": digest}
            for bom in (cdx, spdx):
                payload = raw(bom)
                clean = import_bytes(payload, declared_binding=binding, artifact_path=artifact)
                self.assertEqual(2, len(clean["limitations"]))
                self.assertEqual("MATCHED", select_evidence(clean, document_sha256=hashlib.sha256(payload).hexdigest(), artifact_sha256=digest)["status"])

            del cdx["dependencies"]
            spdx["files"] = [{"SPDXID": "SPDXRef-uncollected-file", "fileName": "./release/resource.txt"}]
            for bom, reason_fragment in ((cdx, "dependency graph is opaque"), (spdx, "files are outside")):
                with self.subTest(incomplete=reason_fragment):
                    payload = raw(bom)
                    record = import_bytes(payload, declared_binding=binding, artifact_path=artifact)
                    selector = {"document_sha256": hashlib.sha256(payload).hexdigest(), "artifact_sha256": digest}
                    self.assertEqual("DECLARED", record["source"]["generator"]["status"])
                    self.assertEqual("DECLARED", record["source"]["created"]["status"])
                    self.assertTrue(all(item["identityState"] == "resolved" for item in record["components"]))
                    self.assertTrue(all(item["state"] == "resolved" for item in record["relationships"]))
                    selected = select_evidence(record, **selector)
                    self.assertEqual("PARTIAL", selected["status"])
                    self.assertTrue(any(reason_fragment in reason for reason in selected["reasons"]))
                    self.assertEqual(record["limitations"], selected["reasons"])

                    rejected = select_evidence(dict(record, status="ACCEPTED"), **selector)
                    self.assertEqual("UNRESOLVED", rejected["status"])
                    self.assertIn("import limitations", rejected["reasons"][0])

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
            command = [sys.executable, "-m", "jjamtong.tools.sbom_evidence", "--input", str(source), "--output", str(output)]
            first = subprocess.run(command, cwd=Path(__file__).parents[1], capture_output=True, text=True)
            self.assertEqual(0, first.returncode, first.stderr)
            first_bytes = output.read_bytes()
            second = subprocess.run(command, cwd=Path(__file__).parents[1], capture_output=True, text=True)
            self.assertEqual(0, second.returncode, second.stderr)
            self.assertEqual(first_bytes, output.read_bytes())
            bad.write_text("{")
            failed = subprocess.run([sys.executable, "-m", "jjamtong.tools.sbom_evidence", "--input", str(bad), "--output", str(output)], cwd=Path(__file__).parents[1], capture_output=True, text=True)
            self.assertEqual(2, failed.returncode)
            self.assertEqual(first_bytes, output.read_bytes())


if __name__ == "__main__":
    unittest.main()
