"""Recovery must follow each publication record, independent of batch order."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.parallel_isolation.probe import STATE, Task
from .probe import launch


class ParallelRestartTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.left = Task("reed", "delta/raw", "green")
        self.right = Task("snow", "peak", "white")
        self.report = Task("chart", "plots/chart", "daily", ("reed", "snow"))
        self.tasks = [self.report, self.left, self.right]

    def check(self, rows, task, status, attempts):
        row = rows[task.name]
        self.assertEqual((row["status"], row["attempts"]), (status, attempts), task.name)

    def test_either_record_can_be_published_first(self):
        for first, other in ((self.left, self.right), (self.right, self.left)):
            with self.subTest(first=first.name):
                root = self.root / first.name
                root.mkdir()
                self.assertIsNone(launch(root, self.tasks, first=first.name))
                self.assertFalse((root / self.report.scope).exists())
                outputs = [(root / t.scope).read_bytes() for t in (first, other)]
                records = {p.parent.parent.name: (p.name, p.read_bytes())
                           for p in (root / STATE).glob("*/1/*")}
                rows = launch(root, self.tasks[::-1], faults={first.name: "fail"})
                self.assertEqual(records, {
                    rows[first.name]["fingerprint"]: ("result", b"passed"),
                    rows[other.name]["fingerprint"]: ("pending", b"passed"),
                })
                self.check(rows, first, "cached", 1)
                self.check(rows, other, "passed", 2)
                self.check(rows, self.report, "passed", 1)
                self.assertEqual(outputs, [(root / t.scope).read_bytes() for t in (first, other)])

    def test_changed_published_output_requires_a_new_attempt(self):
        self.assertIsNone(launch(self.root, self.tasks, first=self.left.name))
        output = self.root / self.left.scope
        expected = output.read_bytes()
        output.write_bytes(b"changed")
        rows = launch(self.root, self.tasks)
        self.check(rows, self.left, "passed", 2)
        self.assertEqual(output.read_bytes(), expected)
        self.check(rows, self.right, "passed", 2)
        self.check(rows, self.report, "passed", 1)

    def test_pending_attempt_counts_only_against_its_own_budget(self):
        self.assertIsNone(launch(self.root, self.tasks, first=self.right.name))
        for count, fault, status in ((2, "wrong", "invalid"), (3, "fail", "failed"),
                                     (3, None, "exhausted")):
            rows = launch(self.root, self.tasks, faults={self.left.name: fault} if fault else {})
            self.check(rows, self.left, status, count)
            self.check(rows, self.right, "cached", 1)
            self.check(rows, self.report, "blocked", 0)
            self.assertFalse((self.root / self.report.scope).exists())

    def test_published_failure_cannot_be_reused(self):
        self.assertIsNone(launch(self.root, self.tasks, first=self.left.name,
                                 faults={self.left.name: "wrong"}))
        rows = launch(self.root, self.tasks, faults={self.left.name: "fail"})
        self.check(rows, self.left, "failed", 2)
        self.check(rows, self.right, "passed", 2)
        self.check(rows, self.report, "blocked", 0)
        rows = launch(self.root, self.tasks)
        self.check(rows, self.left, "passed", 3)
        self.check(rows, self.right, "cached", 2)
        self.check(rows, self.report, "passed", 1)
