import tempfile
from pathlib import Path
import unittest

from experiments.multisignal_preflight.record_oracle import compare, record


class BlindCollectionTest(unittest.TestCase):
    def test_invalid_selections_do_not_save_or_show_a_solution(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "responses.json"
            for values in ("A" * 7, "A" * 9, "Z" * 8):
                with self.assertRaises(ValueError):
                    record(path, values)
                self.assertFalse(path.exists())

    def test_seal_is_checked_before_comparison_and_overwrites_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "responses.json"
            sha = record(path, "C" * 8)
            self.assertTrue(compare(path, sha))
            with self.assertRaises(FileExistsError):
                record(path, "A" * 8)
            path.write_bytes(path.read_bytes() + b" ")
            with self.assertRaises(ValueError):
                compare(path, sha)
