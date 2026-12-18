import unittest

from .oracle import validate


REPORT = """cold 1 1
repeat 0 0
accessor 0 0
private 0 0
next_tx 0 0
declared 1 1
cleared 1 1
new_session 1 1
new_repeat 0 0
"""


class OracleTest(unittest.TestCase):
    def test_expected_report(self):
        self.assertIsNone(validate(REPORT))

    def test_equal_total_cannot_hide_a_read_in_the_wrong_context(self):
        shifted = REPORT.replace("next_tx 0 0", "next_tx 1 1").replace("cleared 1 1", "cleared 0 0")
        with self.assertRaises(ValueError):
            validate(shifted)

    def test_each_counter_matters_independently(self):
        for line in REPORT.splitlines():
            phase, prepared, completed = line.split()
            for changed in (f"{phase} 2 {completed}", f"{phase} {prepared} 2"):
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    validate(REPORT.replace(line, changed))

    def test_missing_duplicate_reordered_or_malformed_evidence(self):
        for output in (
            "", REPORT[:-1], REPORT + "\n", REPORT.replace("\n", "\r\n"),
            REPORT.replace("cold 1 1\n", ""), REPORT + "cold 1 1\n",
            REPORT.replace("private", "accessor"),
            REPORT.replace("accessor 0 0\nprivate 0 0", "private 0 0\naccessor 0 0"),
            REPORT.replace("cold 1 1", "cold  1 1"),
        ):
            with self.subTest(output=output), self.assertRaises(ValueError):
                validate(output)
