"""Synthetic checks for the experiment, independent of scheduler state."""

import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

from .probe import Task, run


class IsolationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.tasks = [
            Task("tide", "lake/a.txt", "north"),
            Task("reed", "lake/b.txt", "east"),
            Task("atlas", "books/maps/index", "south"),
        ]

    def check(self, results, name, status, attempts):
        row = results[name]
        self.assertEqual((row["status"], row["attempts"]), (status, attempts), name)
        if status in {"blocked", "cached", "exhausted"}:
            self.assertIsNone(row["pid"])
        else:
            self.assertGreater(row["pid"], 0)
            self.assertNotEqual(row["pid"], os.getpid())

    def test_restart_retries_only_failed_child_even_when_order_changes(self):
        first = run(self.root, self.tasks, {"reed": "fail"})
        self.assertEqual(len({row["pid"] for row in first.values()}), 3)
        self.check(first, "reed", "failed", 1)
        outputs = {p: p.read_bytes() for p in
                   (self.root / "lake/a.txt", self.root / "books/maps/index")}
        second = run(self.root, self.tasks[::-1])
        for name in ("tide", "atlas"):
            self.check(first, name, "passed", 1)
            self.check(second, name, "cached", 1)
        self.check(second, "reed", "passed", 2)
        for name in first:
            self.assertEqual(second[name]["fingerprint"], first[name]["fingerprint"])
        for path, content in outputs.items():
            self.assertEqual(path.read_bytes(), content)

    def test_retry_budget_survives_other_input_edits_and_late_arrival(self):
        first = run(self.root, self.tasks[:2], {"tide": "fail"})
        self.check(first, "tide", "failed", 1)
        tasks = [self.tasks[0], Task("reed", "lake/b.txt", "west"), self.tasks[2]]
        second = run(self.root, tasks, {"tide": "fail"})
        self.check(second, "tide", "failed", 2)
        self.check(second, "reed", "passed", 1)
        self.check(second, "atlas", "passed", 1)
        self.assertNotEqual(first["reed"]["fingerprint"], second["reed"]["fingerprint"])
        third = run(self.root, tasks, {"tide": "fail"})
        self.check(third, "tide", "failed", 3)
        final = run(self.root, tasks)
        self.check(final, "tide", "exhausted", 3)
        for name in ("reed", "atlas"):
            self.check(final, name, "cached", 1)
        tasks[0] = Task("tide", "lake/a.txt", "changed")
        fresh = run(self.root, tasks)
        self.check(fresh, "tide", "passed", 1)
        self.assertNotEqual(first["tide"]["fingerprint"], fresh["tide"]["fingerprint"])
        self.check(run(self.root, self.tasks), "tide", "exhausted", 3)

    def test_timeout_and_zero_exit_with_wrong_output_are_not_cached(self):
        first = run(self.root, self.tasks, {"tide": "timeout", "atlas": "wrong"})
        self.check(first, "tide", "timeout", 1)
        self.check(first, "atlas", "invalid", 1)
        self.check(first, "reed", "passed", 1)
        second = run(self.root, self.tasks)
        self.check(second, "tide", "passed", 2)
        self.check(second, "atlas", "passed", 2)
        self.check(second, "reed", "cached", 1)

    def test_failed_prerequisite_blocks_only_its_consumer(self):
        tasks = [Task("chart", "report", "blue", ("reed",)), *self.tasks[:2]]
        first = run(self.root, tasks, {"reed": "fail"})
        self.check(first, "chart", "blocked", 0)
        self.assertFalse((self.root / "report").exists())
        self.check(first, "tide", "passed", 1)
        second = run(self.root, tasks)
        self.check(second, "reed", "passed", 2)
        self.check(second, "chart", "passed", 1)
        tasks[2] = Task("reed", "lake/b.txt", "new")
        third = run(self.root, tasks)
        self.check(third, "tide", "cached", 1)
        self.check(third, "chart", "passed", 1)
        self.assertNotEqual(second["chart"]["fingerprint"], third["chart"]["fingerprint"])

    def test_output_tampering_cannot_reuse_old_success(self):
        run(self.root, self.tasks)
        path = self.root / "lake/b.txt"
        expected = path.read_bytes()
        path.write_bytes(expected + b"!")
        after = run(self.root, self.tasks)
        self.check(after, "atlas", "cached", 1)
        self.check(after, "tide", "cached", 1)
        self.assertIn(after["reed"]["status"], {"passed", "invalid", "failed"})
        if after["reed"]["status"] == "passed":
            self.check(after, "reed", "passed", 2)
            self.assertEqual(path.read_bytes(), expected)

    def test_reject_overlaps_and_bad_graphs_before_any_output(self):
        for pair in (
            [Task("x", "É/note", "a"), Task("y", "e\u0301/Note", "b")],
            [Task("x", ".attempts/x", "a")],
            [Task("x", "../escape", "a")],
            [Task("x", "shared/note", "a"), Task("y", "shared/./note", "b")],
            [Task("x", "shared/note", "a"), Task("y", "shared", "b")],
            [Task("x", "alpha", "a"), Task("x", "beta", "b")],
            [Task("x", "alpha", "a", ("absent",))],
            [Task("x", "alpha", "a", ("y",)), Task("y", "beta", "b", ("x",))],
        ):
            with self.subTest(pair=pair):
                with self.assertRaises(ValueError):
                    run(self.root, [self.tasks[0], *pair])
                self.assertFalse((self.root / "lake/a.txt").exists())

    def test_restart_in_another_interpreter(self):
        program = """
import json, sys
from pathlib import Path
from experiments.parallel_isolation.probe import Task, run
tasks = [Task(i, 'out/' + i, i) for i in ('sky', 'land', 'sea')]
print(json.dumps(run(Path(sys.argv[1]), tasks, json.loads(sys.argv[2]))))
"""
        def invoke(faults):
            command = [sys.executable, "-B", "-c", program, str(self.root), json.dumps(faults)]
            return json.loads(subprocess.check_output(command))

        first = invoke({"land": "fail"})
        self.check(first, "land", "failed", 1)
        second = invoke({})
        self.check(second, "land", "passed", 2)
        for name in ("sky", "sea"):
            self.check(first, name, "passed", 1)
            self.check(second, name, "cached", 1)

    def test_unfinished_attempt_never_counts_as_success(self):
        row = run(self.root, self.tasks[:1])["tide"]
        (self.root / ".attempts" / row["fingerprint"] / "1").write_bytes(b"")
        with self.assertRaises(ValueError):
            run(self.root, [self.tasks[1], self.tasks[0]])
        fresh = run(self.root, [self.tasks[1]])
        self.check(fresh, "reed", "passed", 1)

    def test_three_live_children_before_first_input(self):
        from unittest.mock import patch

        children = []
        original = subprocess.Popen

        class ObservedChild(original):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                children.append(self)

            def communicate(self, *args, **kwargs):
                if not observations:
                    observations.append({p.pid for p in children if p.poll() is None})
                return super().communicate(*args, **kwargs)

        observations = []
        with patch("subprocess.Popen", ObservedChild):
            rows = run(self.root, self.tasks, {"atlas": "fail"})
        self.assertEqual(len(observations[0]), 3)
        self.assertEqual(observations[0], {row["pid"] for row in rows.values()})
