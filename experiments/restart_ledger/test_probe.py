"""Exercise real coordinator exits using only a private synthetic batch."""
import tempfile
import unittest
from pathlib import Path

from .probe import Task, launch


class RestartTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source = Task("pine", "forest/raw", "north")
        self.report = Task("map", "atlas/summary", "blue", ("pine",))
        self.other = Task("wave", "coast", "west")
        self.tasks = [self.report, self.source, self.other]

    def check(self, rows, name, status, attempts):
        row = rows[name]
        self.assertEqual((row["status"], row["attempts"]), (status, attempts), name)

    def test_same_output_before_and_after_commit_has_different_recovery(self):
        outputs = []
        for point, status, attempts in (("before", "passed", 2), ("after", "cached", 1)):
            with self.subTest(point=point):
                root = self.root / point
                root.mkdir()
                self.assertIsNone(launch(root, self.tasks, crash=("pine", point)))
                outputs.append((root / self.source.scope).read_bytes())
                self.assertFalse((root / self.report.scope).exists())
                rows = launch(root, self.tasks[::-1])
                self.check(rows, "pine", status, attempts)
                self.check(rows, "map", "passed", 1)
                self.assertEqual((root / self.source.scope).read_bytes(), outputs[-1])
        self.assertEqual(outputs[0], outputs[1])

    def test_three_incomplete_attempts_block_only_the_dependent(self):
        first = launch(self.root, [self.other])
        self.check(first, "wave", "passed", 1)
        saved = (self.root / self.other.scope).read_bytes()
        for _ in range(3):
            self.assertIsNone(launch(self.root, self.tasks, crash=("pine", "before")))
        rows = launch(self.root, self.tasks[::-1], faults={"wave": "fail"})
        self.check(rows, "pine", "exhausted", 3)
        self.check(rows, "map", "blocked", 0)
        self.check(rows, "wave", "cached", 1)
        self.assertEqual(rows["wave"]["fingerprint"], first["wave"]["fingerprint"])
        self.assertEqual((self.root / self.other.scope).read_bytes(), saved)
        self.assertFalse((self.root / self.report.scope).exists())

    def test_committed_failure_and_incomplete_retry_share_one_budget(self):
        self.assertIsNone(launch(self.root, self.tasks, crash=("pine", "after"),
                                 faults={"pine": "wrong"}))
        self.assertIsNone(launch(self.root, self.tasks, crash=("pine", "before")))
        rows = launch(self.root, self.tasks, faults={"pine": "fail"})
        self.check(rows, "pine", "failed", 3)
        self.check(rows, "map", "blocked", 0)
        final = launch(self.root, self.tasks)
        self.check(final, "pine", "exhausted", 3)
        self.check(final, "map", "blocked", 0)

    def test_changed_output_invalidates_committed_success(self):
        self.assertIsNone(launch(self.root, self.tasks, crash=("pine", "after")))
        path = self.root / self.source.scope
        expected = path.read_bytes()
        path.write_bytes(expected + b"!")
        rows = launch(self.root, self.tasks)
        self.check(rows, "pine", "passed", 2)
        self.assertEqual(path.read_bytes(), expected)
        self.check(rows, "map", "passed", 1)

    def test_changed_prerequisite_does_not_inherit_old_consumer_success(self):
        self.assertIsNone(launch(self.root, self.tasks, crash=("map", "after")))
        old = launch(self.root, self.tasks)
        self.check(old, "map", "cached", 1)
        revised = Task("pine", "forest/raw", "south")
        tasks = [self.report, self.other, revised]
        blocked = launch(self.root, tasks, faults={"pine": "fail"})
        self.check(blocked, "map", "blocked", 0)
        self.check(blocked, "wave", "cached", 1)
        fresh = launch(self.root, tasks)
        self.check(fresh, "pine", "passed", 2)
        self.check(fresh, "map", "passed", 1)
        self.assertNotEqual(old["map"]["fingerprint"], fresh["map"]["fingerprint"])

    def test_newer_interruption_supersedes_older_success_even_when_bytes_match(self):
        tasks = [self.other]
        first = launch(self.root, tasks)
        self.check(first, "wave", "passed", 1)
        output = self.root / self.other.scope
        original = output.read_bytes()
        output.unlink()
        self.assertIsNone(launch(self.root, tasks, crash=("wave", "before")))
        self.assertEqual(output.read_bytes(), original)
        self.check(launch(self.root, tasks), "wave", "passed", 3)
        self.check(launch(self.root, tasks), "wave", "cached", 3)
