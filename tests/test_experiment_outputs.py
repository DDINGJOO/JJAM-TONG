"""Test actual CLI defaults without launching databases, Java, or HTTP requests."""
import argparse
from importlib import import_module
from pathlib import Path
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ("architecture_lab.lab", [], "output", "architecture-lab"),
    ("execution_lab.compare", ["--expected-target-revision", "abc"], "output", "execution-comparison.json"),
    ("execution_lab.pinning", ["--java21", "jdk21", "--java-new", "new"], "output", "execution-pinning"),
    ("reconciliation_lab.run", [], "output", "reconciliation-lab"),
    ("storage_lab.run", [], "output", "storage-lab"),
    ("storage_lab.federation", [], "output", "storage-lab/federation.json"),
    ("storage_lab.report", [], "input", "storage-lab"),
    ("storage_topology_lab.run", ["run"], "output", "storage-topology-lab/run.json"),
    ("storage_topology_lab.run", ["validate"], "output", "storage-topology-lab/run.json"),
)


class ExperimentOutputTests(unittest.TestCase):
    def parse(self, name, argv):
        module = import_module("experiments." + name)
        # Stop immediately after registering all arguments, before any lab side effects.
        with patch.object(argparse.ArgumentParser, "parse_args", autospec=True,
                          side_effect=StopIteration) as parse:
            with self.assertRaises(StopIteration):
                module.main()
            parser = parse.call_args.args[0]
        return parser.parse_args(argv)

    def test_raw_results_stay_in_experiments(self):
        for name, argv, option, expected in CASES:
            with self.subTest(name=name, argv=argv):
                value = getattr(self.parse(name, argv), option)
                self.assertEqual(ROOT / value, ROOT / "experiments/results" / expected)

    def test_explicit_paths_are_preserved(self):
        for name, argv, option, _ in CASES:
            with self.subTest(name=name, argv=argv):
                args = self.parse(name, argv + ["--" + option, "custom/path"])
                self.assertEqual(Path(getattr(args, option)), Path("custom/path"))

    def test_public_report_keeps_documentation_destination(self):
        args = self.parse("storage_lab.report", [])
        self.assertEqual(args.output, ROOT / "docs/experiments/storage-engine-run.json")
