"""#11 · Restart with and without complete paged-read evidence."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from .adapters import settings
from .reconcile import Store, work
from .restart_history import summarize
from .test_paged_recovery import PagedSource


SOURCE = "synthetic:dispatch"
CONFIG = settings(("jobs/",))
TIMES = [10, 15, 20, 25]


def write_attempts(root, times):
    with closing(Store(root / "work.sqlite", SOURCE, CONFIG)) as store, \
            closing(sqlite3.connect(root / "history.sqlite")) as journal:
        journal.execute("CREATE TABLE IF NOT EXISTS attempts("
                        "at INTEGER NOT NULL, checked INTEGER, error TEXT)")
        for at in times:
            files = {"jobs/run": f"{at:040x}", "jobs/queue": "a" * 40}
            source = PagedSource(SOURCE, CONFIG, f"{at:040x}", files)
            if at == 15:
                del source.pages[1]
            if at == 20:
                source.pages[1] = OSError()
            store.schedule(at, interval=5)
            result = work(store, source, at)
            if result["status"] not in ("published", "failed"):
                raise RuntimeError(result["status"])
            state = store.state()
            with journal:
                journal.execute("INSERT INTO attempts VALUES (?, ?, ?)",
                                (at, state["checked_at"], state["error"]))


class RestartHistoryTests(unittest.TestCase):
    def test_recovery_preserves_failed_reads_across_processes(self):
        with tempfile.TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            for times, last in ((TIMES[:3], 10), (TIMES[3:], 25)):
                subprocess.run([sys.executable, "-B", "-m", __spec__.name, directory,
                                *map(str, times)], check=True)
                with closing(Store(root / "work.sqlite", SOURCE, CONFIG)) as store, \
                        closing(sqlite3.connect(root / "history.sqlite")) as journal:
                    observed = [row[0] for row in store.db.execute(
                        "SELECT observed_at FROM observations ORDER BY sequence")]
                    recovered = last == 25
                    self.assertEqual(observed, [10, 25] if recovered else [10])
                    self.assertEqual(store.state()["error"],
                                     None if recovered else "source_unavailable:1")
                    self.assertEqual(store.state()["checked_at"], last)
                    self.assertEqual(store.current()["files"]["jobs/run"], f"{last:040x}")
                    self.assertEqual(summarize(journal, TIMES if recovered else TIMES[:3], observed),
                                     dict(last_success=last, invalid=[], gaps=[
                                         (15, 10, "missing_page:1"),
                                         (20, 10, "source_unavailable:1"),
                                     ]))


if __name__ == "__main__":
    write_attempts(Path(sys.argv[1]), [int(t) for t in sys.argv[2:]])
