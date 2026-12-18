"""Independent source-bootstrap gold; it never starts the synthetic applications."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tests/fixtures/application_discovery"
ORACLE = json.loads((FIXTURE / "discovery-oracle.json").read_text(encoding="utf-8"))
JAVA_HOME = Path(os.environ.get(
    "JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"
))
LOCATION_FIELDS = ("module", "className", "path", "line", "typeEvidence")


def collection_state(snapshot: dict) -> str:
    """Project the optional object without treating an absent collector as zero applications."""
    discovery = snapshot.get("applicationDiscovery")
    return "NOT_COLLECTED" if discovery is None else discovery["status"]


def canonical_locations(records: list[dict]) -> list[tuple]:
    return sorted(tuple(record[field] for field in LOCATION_FIELDS) for record in records)


def candidate_locations(snapshot: dict) -> list[tuple]:
    records = snapshot["applicationDiscovery"]["records"]
    return canonical_locations([record for record in records if record["status"] == "CANDIDATE"])


@unittest.skipUnless((JAVA_HOME / "bin" / "javac").is_file(), "An explicit JDK 21 installation is required")
class ApplicationDiscoveryGoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for relative, expected_hash in ORACLE["sourceSha256"].items():
            actual_hash = hashlib.sha256((FIXTURE / relative).read_bytes()).hexdigest()
            if actual_hash != expected_hash:
                raise AssertionError(f"frozen gold source hash changed: {relative}")
        for relative, expected_hash in ORACLE["layoutSha256"].items():
            actual_hash = hashlib.sha256((FIXTURE / relative).read_bytes()).hexdigest()
            if actual_hash != expected_hash:
                raise AssertionError(f"frozen gold layout hash changed: {relative}")
        cls._temporary = tempfile.TemporaryDirectory()
        cls._directory = Path(cls._temporary.name)
        cls.candidate_only = cls.collect("candidate-only-layout.json", "candidate-only.json")
        cls.candidate_only_rerun = cls.collect("candidate-only-layout.json", "candidate-only-rerun.json")
        cls.partial = cls.collect("source-layout.json", "partial.json")
        cls.relocated = cls.collect("relocated-candidate-only-layout.json", "relocated.json")
        cls.expanded_partial = cls.collect("expanded-source-layout.json", "expanded-partial.json")

    @classmethod
    def tearDownClass(cls):
        cls._temporary.cleanup()

    @classmethod
    def collect(cls, layout_name: str, output_name: str) -> dict:
        output = cls._directory / output_name
        run = subprocess.run(
            [".local/storage-lab/venv/bin/python", "-m", "tools.service_analysis.collect",
             "--source", str(FIXTURE), "--module-layout", str(FIXTURE / layout_name),
             "--output", str(output), "--java-home", str(JAVA_HOME), "--deadline", "40"],
            cwd=REPO, text=True, capture_output=True, timeout=80,
        )
        if run.returncode:
            raise AssertionError(run.stderr[-2000:])
        return json.loads(output.read_text(encoding="utf-8"))

    def test_missing_optional_discovery_is_not_collected_not_zero_applications(self):
        self.assertEqual("NOT_COLLECTED", collection_state({"schema": "jjamtong.service-source.v1"}))

    def test_unambiguous_direct_static_forms_are_candidate_only_at_all_frozen_locations(self):
        self.assertEqual(ORACLE["expectedStatuses"]["candidateOnly"], collection_state(self.candidate_only))
        discovery = self.candidate_only["applicationDiscovery"]
        self.assertEqual(ORACLE["sourceSchema"], discovery["schema"])
        self.assertEqual("spring-static-run.v2", discovery["policy"])
        candidates = [record for record in discovery["records"] if record["status"] == "CANDIDATE"]
        self.assertEqual(ORACLE["independentDenominator"]["count"], len(candidates))
        self.assertEqual(canonical_locations(ORACLE["candidates"]), canonical_locations(candidates))
        self.assertEqual(len(candidates), len({record["id"] for record in candidates}))
        self.assertTrue(all(record["ownerMethodId"] for record in candidates))
        self.assertTrue(all(record["kind"] == "SPRING_APPLICATION_STATIC_RUN" for record in candidates))
        self.assertTrue(all(record["column"] > 0 and record["reasonCodes"] for record in candidates))

    def test_relocated_modules_retain_every_distinct_candidate_location(self):
        self.assertEqual(ORACLE["expectedStatuses"]["candidateOnly"], collection_state(self.relocated))
        self.assertEqual(ORACLE["relocatedDenominator"]["count"], len(candidate_locations(self.relocated)))
        self.assertEqual(canonical_locations(ORACLE["relocatedCandidates"]), candidate_locations(self.relocated))
        modules = {module["id"]: module["sourceFiles"] for module in self.relocated["modules"]}
        self.assertEqual({"relocated-primary": 1, "relocated-secondary": 1}, modules)

    def test_bootstrap_records_are_deterministic_across_identical_reruns(self):
        self.assertEqual(
            self.candidate_only["applicationDiscovery"]["records"],
            self.candidate_only_rerun["applicationDiscovery"]["records"],
        )

    def test_parse_failure_makes_bootstrap_collection_partial_without_dropping_valid_candidates(self):
        self.assertEqual(ORACLE["expectedStatuses"]["partial"], collection_state(self.partial))
        self.assertEqual(
            ["uncertain/src/main/java/example/uncertain/Broken.java"],
            [diagnostic["path"] for diagnostic in self.partial["fileDiagnostics"]],
        )
        self.assertEqual(canonical_locations(ORACLE["candidates"]), candidate_locations(self.partial))

    def test_partial_collection_retains_relocated_candidates_and_marks_invalid_forms_non_successful(self):
        self.assertEqual(ORACLE["expectedStatuses"]["partial"], collection_state(self.expanded_partial))
        self.assertEqual(
            canonical_locations(ORACLE["candidates"] + ORACLE["relocatedCandidates"]),
            candidate_locations(self.expanded_partial),
        )
        records = self.expanded_partial["applicationDiscovery"]["records"]
        fields = ("path", "line", "status", "typeEvidence", "reasonCode")
        actual = sorted(
            (record["path"], record["line"], record["status"], record["typeEvidence"], record["reasonCodes"][0])
            for record in records if record["status"] != "CANDIDATE"
        )
        expected = sorted(tuple(record[field] for field in fields) for record in ORACLE["expectedNonCandidates"])
        self.assertTrue(set(expected).issubset(actual))

    def test_ambiguous_or_unrelated_names_do_not_become_spring_candidates(self):
        candidate_paths = {location[2] for location in candidate_locations(self.expanded_partial)}
        self.assertFalse(candidate_paths.intersection(ORACLE["mustNotBecomeCandidates"]))

    def test_bootstrap_collection_preserves_the_frozen_endpoint_projection_and_graph(self):
        projection = [{key: endpoint[key] for key in ORACLE["endpointProjection"][0]}
                      for endpoint in self.candidate_only["endpoints"]]
        self.assertEqual(ORACLE["endpointProjection"], projection)
        self.assertEqual([], self.candidate_only["edges"])

    def test_bootstrap_record_privacy_is_limited_to_the_contract_fields_and_relative_paths(self):
        records = self.expanded_partial["applicationDiscovery"]["records"]
        self.assertTrue(records)
        self.assertTrue(all(sorted(record) == ORACLE["recordFields"] for record in records))
        self.assertTrue(all(not Path(record["path"]).is_absolute() and ".." not in Path(record["path"]).parts
                            for record in records))
        serialized = json.dumps(records, sort_keys=True)
        for forbidden in ORACLE["bootstrapRecordForbiddenText"]:
            self.assertNotIn(forbidden, serialized)

    def test_limitations_preserve_candidate_only_scope_and_unfinished_forms(self):
        limitations = self.candidate_only["applicationDiscovery"]["limitations"]
        self.assertTrue(limitations)
        self.assertTrue(all({"code", "message"}.issubset(item) for item in limitations))
        rendered = json.dumps(limitations, sort_keys=True).lower()
        self.assertIn("not proof of application startup, registered apis, or observed requests", rendered)
        for unfinished in ORACLE["explicitlyUnfinished"]:
            self.assertIn(unfinished, rendered)


if __name__ == "__main__":
    unittest.main()
