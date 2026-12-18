"""Regression evidence for misdeclared or ambiguous analysis-policy metadata."""
import json
from pathlib import Path
import tempfile
import unittest

from experiments.callgraph_strategy.run import valid_probe
from experiments.callgraph_strategy.test_context_policy import probe_payload


class PolicyBoundaryTest(unittest.TestCase):
    def check_payload(self, payload):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "raw.json"
            path.write_text(json.dumps(payload))
            return valid_probe(path, expected_algorithm=payload["algorithm"])

    def test_zero_cfa_records_type_heap_without_allocation_flags(self):
        payload = probe_payload("0-CFA")
        payload["analysisPolicy"]["configuredHeapAbstraction"].update(flags=0, flagNames=[])
        self.assertEqual(self.check_payload(payload)["algorithm"], "0-CFA")
        payload["analysisPolicy"]["configuredHeapAbstraction"].update(flags=31, flagNames=["ALLOCATIONS", "SMUSH_STRINGS", "SMUSH_THROWABLES", "SMUSH_PRIMITIVE_HOLDERS", "SMUSH_MANY"])
        with self.assertRaises(ValueError): self.check_payload(payload)

    def test_ncfa_cannot_claim_an_unrelated_runtime_builder(self):
        payload = probe_payload("NCFA-1")
        payload["analysisPolicy"]["runtimeBuilderClass"] = "com.ibm.wala.ipa.callgraph.propagation.cfa.ZeroXCFABuilder"
        with self.assertRaises(ValueError): self.check_payload(payload)

    def test_ncfa_depth_requires_integer_excluding_boolean(self):
        for depth in (True, 1.0, "1"):
            payload = probe_payload("NCFA-1")
            payload["analysisPolicy"]["configuredCallStringDepth"] = depth
            with self.subTest(depth=depth), self.assertRaises(ValueError): self.check_payload(payload)

    def test_nonapplicable_depth_is_explicit_not_missing(self):
        payload = probe_payload("0-1-CFA")
        payload["analysisPolicy"].pop("configuredCallStringDepth")
        with self.assertRaises(ValueError): self.check_payload(payload)
