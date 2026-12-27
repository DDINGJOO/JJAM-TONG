"""Offline #375 checks against JavaParser and WALA output from compiled Java."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from experiments.static_call_cycles.prepare import (
    PROVENANCE_FIELDS, Fixture, invoke, publish, run_main, runtime, workspace,
)
from jjamtong.tools.method_evidence.evidence import BUILD_FIELDS, create_index
from tests.test_static_call_paths import ANALYZERS, OfflineJava, sha

KINDS = {"javaparser": "declared-call", "wala": "possible-call"}


class StaticCallCyclesJavaProvenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        available = runtime()
        if available is None:
            raise unittest.SkipTest("offline JDK 21 and pinned analyzer dependencies are required")
        home, jars, cls.versions = available
        temporary = workspace()
        cls.addClassCleanup(temporary.cleanup)
        cls.java = OfflineJava(home, Path(temporary.name), jars)
        cls.fixtures = {
            layout: (publish(cls.java, layout, broken=False), publish(cls.java, layout, broken=True))
            for layout in ("root", "nested")
        }

    def assert_call(self, tool, kind, caller, target, fixture: Fixture):
        records = [record for record in tool["calls"]
                   if (record["caller"], record["target"], record["kind"]) == (caller, target, kind)]
        self.assertEqual(len(records), 1)
        record = records[0]
        if kind == "declared-call":
            line = (fixture.source_root / record["source"]).read_text(encoding="utf-8").splitlines()[record["line"] - 1]
            self.assertIn(target["name"] + "(", line)
        else:
            self.assertGreaterEqual(record["bytecodeIndex"], 0)

    def test_real_producers_and_merged_indexes(self):
        self.assertRegex(self.java.properties["java.version"], r"^21(?:[.+-]|$)")
        for layout, (cycle, broken) in self.fixtures.items():
            for variant, fixture, target in (("cycle", cycle, cycle.selected), ("overload", broken, broken.overload)):
                with self.subTest(layout=layout, variant=variant):
                    analysis = json.loads(fixture.publication.read_bytes())
                    index = json.loads(fixture.index.read_bytes())
                    self.assertEqual(index["schema"], "jjamtong.method-index.v1")
                    self.assertEqual(index["staticEvidence"], analysis["tools"])
                    self.assertEqual(index["input"], analysis["input"])
                    self.assertEqual(index["provenance"], analysis["provenance"])
                    self.assertEqual(index["provenance"]["javaVersion"], self.java.properties["java.version"])
                    identity = fixture.approval["buildIdentity"]
                    self.assertEqual(index["buildIdentity"], {key: fixture.manifest[key] for key in BUILD_FIELDS})
                    self.assertEqual(index["buildIdentity"], identity)
                    self.assertEqual(analysis["input"]["artifactSha256"], sha(fixture.artifact.read_bytes()))
                    for field in PROVENANCE_FIELDS:
                        self.assertEqual(index[field], fixture.approval[field])
                    for analyzer, kind in KINDS.items():
                        tool = analysis["tools"][analyzer]
                        self.assertEqual(tool["version"], self.versions[analyzer])
                        self.assert_call(tool, kind, fixture.selected, fixture.bridge, fixture)
                        self.assert_call(tool, kind, fixture.bridge, target, fixture)
                        other_target = fixture.selected if variant == "overload" else fixture.overload
                        self.assertFalse(any(record["caller"] == fixture.bridge and record["target"] == other_target
                                             for record in tool["calls"]))
            self.assertEqual(cycle.selected, broken.selected)
            self.assertEqual(cycle.approval["configSha256"], broken.approval["configSha256"])
            before, after = (fixture.approval["buildIdentity"] for fixture in (cycle, broken))
            self.assertEqual({key for key in BUILD_FIELDS if before[key] != after[key]}, {"artifactSha256"})

    def test_cli_returns_exact_cycles_and_rejects_overload_as_return_edge(self):
        for layout, (cycle, broken) in self.fixtures.items():
            for variant, fixture in (("cycle", cycle), ("overload", broken)):
                with self.subTest(layout=layout, variant=variant):
                    code, result = invoke(fixture.index, fixture.approval, fixture.selected)
                    self.assertEqual(code, 0, result)
                    self.assertEqual(result["observation"], "NOT_COLLECTED")
                    self.assertEqual(result["provenance"],
                                     {key: fixture.approval[key] for key in (*PROVENANCE_FIELDS, "fileSha256")})
                    self.assertIn(result["status"], ("FOUND", "PARTIAL") if variant == "cycle" else ("NO_CYCLE",))
                    self.assertEqual(set(result["analyzers"]), set(ANALYZERS))
                    analysis = json.loads(fixture.publication.read_bytes())
                    for analyzer, kind in KINDS.items():
                        outcome = result["analyzers"][analyzer]
                        tool = analysis["tools"][analyzer]
                        self.assertEqual(outcome["version"], tool["version"])
                        if variant == "overload":
                            self.assertEqual((outcome["status"], outcome["cycles"]), ("NO_CYCLE", []))
                            continue
                        self.assertIn(outcome["status"], ("FOUND", "PARTIAL"))
                        if outcome["status"] == "PARTIAL":
                            self.assertTrue(outcome["reasons"])
                        (route,) = outcome["cycles"]
                        methods, edges = route["methods"], route["edges"]
                        self.assertEqual(methods, [fixture.selected, fixture.bridge, fixture.selected])
                        self.assertEqual([edge["kind"] for edge in edges], [kind, kind])
                        for edge, caller, target in zip(edges, methods, methods[1:]):
                            self.assert_call(tool, edge["kind"], caller, target, fixture)

    def assert_rejection(self, outcome, expected_status):
        code, result = outcome
        self.assertEqual(code, 2, result)
        self.assertEqual(set(result), {"status", "reason", "observation"})
        self.assertEqual(result["status"], expected_status, result)
        self.assertEqual(result["observation"], "NOT_COLLECTED")
        self.assertRegex(result["reason"], r"^[A-Z][A-Z0-9_]+$")

    def test_cli_rejects_other_jar_even_with_correct_index_fingerprint(self):
        for layout, pair in self.fixtures.items():
            for prior, current in (pair, pair[::-1]):
                with self.subTest(layout=layout, current=current.approval["analysisRunId"]):
                    approved = dict(current.approval, buildIdentity=prior.approval["buildIdentity"])
                    self.assert_rejection(invoke(current.index, approved, current.selected), "MISMATCH")

    def test_cli_rejects_raw_methods_publication_even_with_correct_file_fingerprint(self):
        for layout, (fixture, _) in self.fixtures.items():
            with self.subTest(layout=layout):
                approved = dict(fixture.approval, fileSha256=sha(fixture.publication.read_bytes()))
                self.assert_rejection(invoke(fixture.publication, approved, fixture.selected), "UNSUPPORTED")

    def test_producer_rejects_missing_jar_and_wrong_prior_analysis(self):
        for layout, (prior, current) in self.fixtures.items():
            with self.subTest(layout=layout):
                analysis = json.loads(prior.publication.read_bytes())
                missing_jar = prior.artifact.with_name("missing.jar")
                output = prior.publication.with_name("must-not-exist.json")
                with self.assertRaisesRegex(AssertionError, "missing source-root, plain artifact, or metadata input"):
                    run_main(self.java, prior.source_root, missing_jar, prior.publication.with_name("manifest.json"),
                             prior.selected["module"], analysis["scope"]["includePackage"], prior.selected["class"], output)
                self.assertFalse(output.exists())
                with self.assertRaises(FileNotFoundError):
                    create_index(analysis, prior.manifest, missing_jar, prior.source_root, "missing-jar")
                with self.assertRaisesRegex(ValueError, "Analysis/manifest build mismatch"):
                    create_index(analysis, current.manifest, current.artifact, current.source_root, "wrong-analysis")


if __name__ == "__main__":
    unittest.main()
