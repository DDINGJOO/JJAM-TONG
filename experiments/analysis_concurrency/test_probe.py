"""Same path, different diagnostic impact, through the disposable HTTP service."""
import unittest

from experiments.workspace_checks.lab import Lab
from jjamtong.platform.evidence.test_contracts import method, rehash, sample
from .probe import compare, pairs


class PairTests(unittest.TestCase):
    def test_pairing_uses_full_build_identity_and_distinct_runs(self):
        inputs = [sample(str(i), str(i % 2)) for i in range(4)]
        self.assertEqual(pairs(inputs), [inputs[::2], inputs[1::2]])
        with self.assertRaises(ValueError):
            pairs(inputs[:3] + [inputs[1]])
        inputs[-1]["buildIdentity"]["module"] = "other"
        rehash(inputs[-1])
        with self.assertRaises(ValueError):
            pairs(inputs)

    def test_diagnostic_moves_without_changing_the_graph(self):
        inputs = [sample("first"), sample("second")]
        for index, owner in zip(inputs, ("entry", "query")):
            tool = index["staticEvidence"]["wala"]
            tool["calls"] = tool["calls"][:1]
            tool["unresolved"] = [{"caller": method(owner), "reason": "call-resolution-failed"}]
            rehash(index)
        with Lab(inputs).open() as lab:
            # Only the owning root reaches the diagnostic in either run.
            self.assertEqual(compare(lab, inputs),
                             {"rejected": 12, "STATIC_CANDIDATES": 10, "PARTIAL": 2})
