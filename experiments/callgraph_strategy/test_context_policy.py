import json
import io
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr

from experiments.callgraph_strategy import run


def probe_payload(algorithm="NCFA-0"):
    policy = dict(run.POLICY_CONTRACTS[algorithm])
    if algorithm == "CHA":
        policy.update({"runtimeBuilderClass": "com.ibm.wala.ipa.callgraph.cha.CHACallGraph",
                       "runtimeContextSelectorClass": None, "runtimeInstanceKeyFactoryClass": None})
    else:
        policy["configuredHeapAbstraction"] = {
            "factory": "com.ibm.wala.ipa.callgraph.propagation.cfa.ZeroXInstanceKeys",
            "flags": 0 if algorithm == "0-CFA" else 31,
            "flagNames": [] if algorithm == "0-CFA" else run.ZERO_X_FLAGS,
        }
    return {"schema": "jjamtong.callgraph-strategy.v1", "status": "complete", "algorithm": algorithm,
            "reflectionPolicy": "NONE", "entrypoint": "example.Main", "includePackage": "example",
            "calls": [{}], "methods": [{}], "unresolved": [], "analysisPolicy": policy}


class ContextPolicyTest(unittest.TestCase):
    def test_default_algorithms_preserve_prior_three_policy_order(self):
        self.assertEqual(run.DEFAULT_ALGORITHMS, ("CHA", "0-CFA", "0-1-CFA"))

    def test_valid_probe_rejects_missing_or_forged_policy_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "raw.json"
            payload = probe_payload()
            del payload["analysisPolicy"]
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                run.valid_probe(path, expected_algorithm="NCFA-0")
            payload = probe_payload()
            payload["analysisPolicy"]["configuredCallStringDepth"] = 1
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                run.valid_probe(path, expected_algorithm="NCFA-0")
            payload = probe_payload()
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(run.valid_probe(path, expected_algorithm="NCFA-0")["algorithm"], "NCFA-0")

    def test_duplicate_and_unknown_algorithms_fail_without_creating_output(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            for selection in (("NCFA-0", "NCFA-0"), ("not-a-policy",)):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                    run.main(["--java-home", str(Path(temp) / "not-java"), "--output", str(output),
                              *sum((["--algorithm", value] for value in selection), [])])
                self.assertEqual(stopped.exception.code, 2)
                self.assertFalse(output.exists())
