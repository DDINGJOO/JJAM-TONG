"""Measurement failures must be evidence, even if a child incorrectly exits zero."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import service_source_cost as cost


class ServiceSourceCostTests(unittest.TestCase):
    def test_missing_output_records_each_observation_and_returns_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            argv = ["cost", "--java-home", str(Path(directory) / "jdk"), "--output", str(output),
                    "--sizes", "1", "--repetitions", "1"]
            with patch.object(cost.sys, "argv", argv), patch.object(cost.subprocess, "run"), \
                    patch.object(cost.subprocess, "check_output", return_value="synthetic JDK version"), \
                    patch.object(cost, "measured", return_value={"exitCode": 0}):
                self.assertEqual(1, cost.main())
            result = json.loads((output / "results.json").read_text())
            self.assertEqual(2, len(result["runs"]))
            self.assertTrue(all(run["result"] == "OUTPUT_MISSING" for run in result["runs"]))
            self.assertTrue(all(run["outputBytes"] is None and run["stderrFile"] for run in result["runs"]))


if __name__ == "__main__":
    unittest.main()
