"""Independent source-bootstrap extension oracle; fixtures are never executed."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[3]
FIXTURE = REPO / "tests/fixtures/bootstrap_extensions"
EXISTING_FIXTURE = REPO / "tests/fixtures/application_discovery"
JAVA_HOME = Path(os.environ.get(
    "JJAMTONG_TEST_JAVA_HOME", "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"
))
COLLECTOR_PYTHON = os.environ.get("JJAMTONG_TEST_PYTHON", sys.executable)


def collect(source, layout):
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "snapshot.json"
        run = subprocess.run(
            [COLLECTOR_PYTHON, "-m", "jjamtong.tools.service_analysis.collect",
             "--source", str(source), "--module-layout", str(layout), "--output", str(output),
             "--java-home", str(JAVA_HOME), "--deadline", "40"],
            cwd=REPO, text=True, capture_output=True, timeout=80,
        )
        if run.returncode:
            raise AssertionError(run.stderr[-2000:])
        return json.loads(output.read_text(encoding="utf-8"))


@unittest.skipUnless((JAVA_HOME / "bin" / "javac").is_file(), "An explicit JDK 21 installation is required")
class BootstrapExtensionGoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = collect(FIXTURE, FIXTURE / "module-layout.json")
        cls.records = cls.snapshot["applicationDiscovery"]["records"]
        cls.methods = {method["id"]: method for method in cls.snapshot["methods"]}

    def record_at(self, path, line):
        return next(record for record in self.records if record["path"] == path and record["line"] == line)

    def test_zero_string_varargs_static_import_is_a_candidate(self):
        record = self.record_at("core/src/main/java/gold/extensions/ZeroStringVarargs.java", 7)
        self.assertEqual(("CANDIDATE", "STATIC_IMPORT", ["STATIC_IMPORT"]),
                         (record["status"], record["typeEvidence"], record["reasonCodes"]))

    def test_multiple_source_known_string_varargs_are_a_candidate(self):
        record = self.record_at("secondary/src/main/java/gold/extensions/ExtendedStaticRuns.java", 7)
        self.assertEqual(("CANDIDATE", "EXPLICIT_IMPORT", ["EXPLICIT_IMPORT"]),
                         (record["status"], record["typeEvidence"], record["reasonCodes"]))

    def test_source_resolved_class_and_string_arrays_are_a_candidate(self):
        record = self.record_at("secondary/src/main/java/gold/extensions/ExtendedStaticRuns.java", 13)
        self.assertEqual(("CANDIDATE", "FULLY_QUALIFIED", ["FULLY_QUALIFIED"]),
                         (record["status"], record["typeEvidence"], record["reasonCodes"]))

    def test_unknown_non_string_arguments_remain_unresolved(self):
        records = [self.record_at("secondary/src/main/java/gold/extensions/NegativeBindings.java", line)
                   for line in (21, 25, 29)]
        self.assertTrue(all(record["status"] == "UNRESOLVED" for record in records))

    def test_wrong_class_array_contents_remain_unresolved(self):
        record = self.record_at("secondary/src/main/java/gold/extensions/NegativeBindings.java", 35)
        self.assertEqual("UNRESOLVED", record["status"])

    def test_ambiguous_type_parameter_and_fqn_root_bindings_never_become_candidates(self):
        records = [self.record_at("secondary/src/main/java/gold/extensions/NegativeBindings.java", line)
                   for line in (8, 12)]
        self.assertTrue(all(record["status"] != "CANDIDATE" for record in records))

    def test_lambda_parameter_and_inherited_receiver_bindings_never_become_candidates(self):
        records = [self.record_at("secondary/src/main/java/gold/extensions/NegativeBindings.java", line)
                   for line in (17, 53)]
        self.assertTrue(all(record["status"] != "CANDIDATE" for record in records))

    def test_inherited_and_local_unqualified_static_import_runs_never_become_candidates(self):
        records = [self.record_at("secondary/src/main/java/gold/extensions/NegativeBindings.java", line)
                   for line in (63, 69)]
        self.assertTrue(all(record["status"] != "CANDIDATE" for record in records))

    def test_initializer_without_callable_owner_is_explicitly_unsupported(self):
        record = self.record_at("secondary/src/main/java/gold/extensions/NegativeBindings.java", 43)
        self.assertEqual(("UNSUPPORTED", None, ["NO_CALLABLE_OWNER"]),
                         (record["status"], record.get("ownerMethodId"), record["reasonCodes"]))

    def test_lambda_bootstrap_is_not_attributed_to_its_enclosing_method(self):
        record = self.record_at("secondary/src/main/java/gold/extensions/NegativeBindings.java", 39)
        self.assertEqual(("UNSUPPORTED", None, ["NO_CALLABLE_OWNER"]),
                         (record["status"], record["ownerMethodId"], record["reasonCodes"]))

    def test_nested_bootstrap_is_attributed_to_the_nested_callable_not_the_enclosing_type(self):
        record = self.record_at("core/src/main/java/gold/extensions/NestedOwner.java", 10)
        owner = self.methods[record["ownerMethodId"]]
        self.assertEqual(("CANDIDATE", "gold.extensions.NestedOwner.NestedApplication", "nestedMethod"),
                         (record["status"], owner["className"], owner["name"]))

    def test_new_collection_retains_frozen_handler_identity_with_versioned_policy(self):
        existing = collect(EXISTING_FIXTURE, EXISTING_FIXTURE / "candidate-only-layout.json")
        oracle = json.loads((EXISTING_FIXTURE / "discovery-oracle.json").read_text(encoding="utf-8"))
        self.assertEqual("spring-static-run.v2", existing["applicationDiscovery"]["policy"])
        self.assertEqual(oracle["endpointProjection"][0]["handlerId"], existing["endpoints"][0]["handlerId"])


if __name__ == "__main__":
    unittest.main()
