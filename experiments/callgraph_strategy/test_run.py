import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import time

from experiments.callgraph_strategy.run import deterministic_jar, valid_probe, wait4_measure


class RunTest(unittest.TestCase):
    def test_deterministic_plain_jar(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); classes = root / "classes"; classes.mkdir(); (classes / "A.class").write_bytes(b"x")
            first, second = root / "one.jar", root / "two.jar"
            deterministic_jar(classes, first); deterministic_jar(classes, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_valid_probe_rejects_empty_and_bad_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "raw.json"; path.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError): valid_probe(path)
            path.write_text(json.dumps({"schema": "jjamtong.callgraph-strategy.v1", "status": "complete"}), encoding="utf-8")
            with self.assertRaises(ValueError): valid_probe(path)

    def test_wait4_timeout_reaps_child_and_preserves_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with (root / "out").open("wb") as out, (root / "err").open("wb") as err:
                result = wait4_measure([sys.executable, "-c", "import time; time.sleep(10)"],
                                       time.monotonic() + 0.05, out, err)
            self.assertTrue(result["timedOut"])
            self.assertNotEqual(result["exitCode"], 0)

    def test_wait4_records_child_metrics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with (root / "out").open("wb") as out, (root / "err").open("wb") as err:
                result = wait4_measure([sys.executable, "-c", "print('ok')"], __import__("time").monotonic() + 5, out, err)
            self.assertEqual(result["exitCode"], 0); self.assertFalse(result["timedOut"])
            self.assertGreaterEqual(result["maxRssBytes"], 0)
