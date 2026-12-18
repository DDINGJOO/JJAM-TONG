"""A committed aggregate can only speak for its own uninterrupted session."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .probe import launch, recover


def window(session, start, count=3):
    return dict(session=session, startSeconds=start, success=count, requests=count)


class SoakRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_only_the_latest_committed_attempt_can_confirm_a_run(self):
        args = self.root, "lake", 10, [window("lake", 0), window("lake", 5, 8)]
        self.assertEqual(recover(*args), "unconfirmed")
        self.assertIsNone(launch(*args, stop="after"))
        self.assertEqual(recover(*args), "complete")
        self.assertIsNone(launch(*args, stop="before"))
        self.assertEqual(recover(*args), "unconfirmed")
        self.assertEqual(launch(*args), "complete")
        self.assertEqual(recover(*args), "complete")

    def test_complementary_sessions_cannot_fill_each_others_gaps(self):
        head = [window("north", 0), window("north", 5)]
        tail = [window("south", 10), window("south", 15)]
        for session, rows in (("north", head), ("south", tail)):
            self.assertIsNone(launch(self.root, session, 20, rows, stop="after"))
        for session, rows in (("north", head), ("south", tail)):
            self.assertEqual(recover(self.root, session, 20, rows), "partial")
            self.assertEqual(recover(self.root, session, 20, head + tail), "unconfirmed")
        self.assertEqual(launch(self.root, "south", 20, head + tail), "partial")
        self.assertEqual(recover(self.root, "south", 20, head + tail), "partial")

    def test_recovery_checks_the_target_and_counts_even_for_valid_inputs(self):
        rows = [window("mist", 0), window("mist", 5)]
        self.assertEqual(launch(self.root, "mist", 10, rows), "complete")
        self.assertEqual(launch(self.root, "dune", 5, [window("dune", 0)]), "complete")
        self.assertEqual(recover(self.root, "mist", 10, rows), "complete")
        self.assertEqual(recover(self.root, "mist", 15, rows), "unconfirmed")
        changed = [window("mist", 0, 7), rows[1]]
        self.assertEqual(recover(self.root, "mist", 10, changed), "unconfirmed")
        self.assertEqual(recover(self.root, "dune", 10, rows), "unconfirmed")

    def test_duplicate_missing_or_invalid_windows_never_count_as_complete(self):
        first, last = window("hill", 0), window("hill", 5, 1)
        for rows in (
            [], [first], [first, first], [first, window("hill", 10)],
            [first, last, window("hill", 10)], [dict(first, startSeconds=False), last],
            [first, dict(last, success=True)], [first, dict(last, requests=1.0)],
            [first, window("hill", 5, 0)], [first, window("hill", 5, -1)],
            [first, dict(last, requests=2)], [first, {}],
        ):
            with self.subTest(rows=rows):
                self.assertEqual(launch(self.root, "hill", 10, rows), "partial")
