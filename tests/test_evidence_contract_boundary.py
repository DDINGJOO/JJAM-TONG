"""Keep inventory linking usable when the experimental graph is absent."""
from pathlib import Path
import subprocess
import sys
import unittest


class EvidenceContractBoundaryTests(unittest.TestCase):
    def test_inventory_links_without_experiments(self):
        # A fresh interpreter also catches imports cached by other tests.
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys, unittest\n"
             "sys.modules['experiments'] = None\n"
             "unittest.main(module=None)\n",
             "jjamtong.tools.build_inventory.test_inventory.InventoryContractTests."
             "test_link_requires_all_five_exact_v1_identity_fields"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_experiment_reexports_the_shared_bridge(self):
        from experiments.evidence_model_lab import model
        from jjamtong.packages.contracts import evidence

        for name in ("EntityKind", "EntityRef", "V1Bridge", "import_v1", "require_exact_bridge"):
            with self.subTest(name=name):
                self.assertIs(getattr(model, name), getattr(evidence, name))
