import hashlib
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from jjamtong.tools.method_evidence import call_cycles as cycles
from tests import test_call_target_delta_from_source as delta


class CycleTests(unittest.TestCase):
    def setUp(self):
        producer = delta.CallTargetDeltaFromIndexesTest()
        self.producer = producer
        producer.setUp()
        self.addCleanup(producer.doCleanups)
        self.path = producer.root / "index.json"
        self.start = delta.symbol("component/kernel", "demo.lib.Entry", "step")
        self.target = delta.symbol("component/kernel", "demo.lib.Visitor", "step")
        self.key = list(self.start.values())
        self.index, _ = producer.publish("first", self.start, [self.target],
                                         neighbor=dict(self.start, descriptor="(I)V"),
                                         sources=["nested/Entry.java"])
        self.wala = self.index["staticEvidence"]["wala"]
        self.parser = self.index["staticEvidence"]["javaparser"]
        self.parser.update(methods=self.wala["methods"].copy(), calls=[], unresolved=[], excluded=[])
        self.back = delta.candidate(self.target, self.start, 10)
        self.wala["calls"].append(self.back)

    def publish(self):
        delta.pin_projection(self.index)
        data = json.dumps(self.index).encode()
        self.path.write_bytes(data)
        return dict(delta.reference(self.index), fileSha256=hashlib.sha256(data).hexdigest(),
                    buildIdentity=self.index["buildIdentity"], configSha256=self.index["configSha256"])

    def query(self):
        return cycles.query(self.path, json.dumps(self.publish()), self.key)

    def test_direction_self_and_analyzer_separation(self):
        self.parser["calls"] = [dict(self.back, kind="declared-call")]
        result = self.query()
        self.assertEqual(result["status"], "FOUND", result)
        self.assertEqual(result["analyzers"]["wala"]["cycles"][0]["methods"],
                         [self.start, self.target, self.start])
        self.assertEqual(result["analyzers"]["javaparser"]["cycles"], [])
        self.wala["calls"].pop()
        self.assertEqual(self.query()["status"], "NO_CYCLE")
        self.parser["calls"].append(dict(self.back, caller=self.start, kind="declared-call"))
        self.assertEqual(self.query()["analyzers"]["javaparser"]["cycles"][0]["methods"],
                         [self.start, self.start])

    def test_empty_calls_do_not_prove_absence_of_cycles(self):
        for tool in (self.parser, self.wala):
            self.parser["calls"] = [dict(self.back, kind="declared-call")]
            tool["calls"] = []
            self.assertEqual(self.query()["status"], "UNKNOWN")

    def test_return_to_other_overload(self):
        self.parser["calls"] = [dict(self.back, kind="declared-call")]
        self.back["target"] = dict(self.start, descriptor="(I)V")
        self.wala["calls"] = [self.wala["calls"][0], self.back]
        self.assertEqual(self.query()["status"], "NO_CYCLE")

    def test_parser_errors_hide_arguments(self):
        private = str(self.path)
        for options in (["inspect", "--project", "call-cycles", "--bogus"],
                        ["inspect", "--project=call-cycles", "--bogus"],
                        ["--bogus", "inspect", "--project", "call-cycles"]):
            proc = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.project_analysis",
                                   *options], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("unrecognized arguments: --bogus", proc.stderr)
        for before in (["--index", private], ["--index=" + private]):
            proc = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.project_analysis",
                                   *before, "call-cycles"], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertNotIn(private, proc.stdout + proc.stderr)
        for extra in ([private], ["--index", private], ["--approval", private, "--approval", private],
                      ["--method", private], ["--unknown=" + private]):
            proc = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.project_analysis",
                                   "call-cycles", "--index", private, *extra], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertNotIn(private, proc.stdout + proc.stderr)

    def test_pins_and_read_boundary(self):
        pins = self.publish()
        for field in pins:
            for changed in ({k: v for k, v in pins.items() if k != field}, dict(pins, **{field: "0"*64})):
                result = cycles.query(self.path, json.dumps(changed), self.key)
                self.assertEqual(set(result), {"status", "reason", "observation"})
        link = self.path.with_suffix(".link")
        link.symlink_to(self.path)
        with patch("builtins.open", side_effect=AssertionError):
            for path, approval, method in ((link, pins, self.key), (self.path, None, self.key),
                                           (self.path, pins, ["unapproved", *self.key[1:]])):
                self.assertEqual(cycles.query(path, json.dumps(approval), method)["status"], "UNKNOWN")
        with patch("os.access", return_value=False):
            self.assertEqual(cycles.query(self.path, json.dumps(pins), self.key)["status"], "UNKNOWN")

    def test_gaps_and_limits(self):
        self.parser["calls"] = [dict(self.back, kind="declared-call")]
        self.wala["unresolved"].append({"reason": "call-resolution-failed"})
        result = self.query()
        self.assertEqual(result["status"], "PARTIAL")
        self.assertTrue(result["analyzers"]["wala"]["cycles"])
        for name, reason in (("MAX_EDGE_VISITS", "SEARCH_LIMIT"), ("MAX_DEPTH", "DEPTH_LIMIT"),
                             ("MAX_PATHS", "OUTPUT_LIMIT")):
            with patch.object(cycles.paths, name, 0):
                report = self.query()["analyzers"]["wala"]
                self.assertIn(reason, report["reasons"])
                self.assertFalse(report["cycles"])
        with patch.object(cycles, "MAX_BYTES", 4):
            self.assertEqual(self.query()["reason"], "INPUT_LIMIT")

    def test_boot_dependency_evidence(self):
        for layout in ("flat", "nested"):
            self.index, _, caller, _, targets = self.producer.pair(layout=layout, synthetic_roots=True)
            self.key = list(caller.values())
            self.index["staticEvidence"]["wala"]["calls"].append(delta.candidate(targets[0], caller, 3))
            self.assertTrue(self.query()["analyzers"]["wala"]["cycles"])
            del self.index["input"]["dependencyArtifacts"]
            self.assertEqual(self.query()["reason"], "DEPENDENCIES_UNVERIFIED")

    def test_nested_format(self):
        for schema, status in (("jjamtong.methods.v2", "UNSUPPORTED"), (None, "UNKNOWN")):
            with patch.dict(self.index["config"], schema=schema):
                result = self.query()
                self.assertEqual(result["status"], status)
                self.assertEqual(set(result), {"status", "reason", "observation"})

    def test_invalid_static_inputs(self):
        for key in ("calls", "methods"):
            with patch.dict(self.wala, {key: None}):
                self.assertEqual(self.query()["status"], "UNKNOWN")
        with patch.dict(self.index, schema="unsupported"):
            self.assertEqual(self.query()["status"], "UNSUPPORTED")
        with patch.dict(self.index["config"]["scope"], includePackage="demo.*"):
            self.assertEqual(self.query()["status"], "UNKNOWN")
        with patch.dict(self.index["provenance"], javaVersion="11.0.18"):
            self.assertEqual(self.query()["status"], "UNKNOWN")
        with patch.dict(self.wala["methods"][0], hasBody=False):
            self.assertNotIn("analyzers", self.query())
