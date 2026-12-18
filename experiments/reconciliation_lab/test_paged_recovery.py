"""#11 · Synthetic pagination for BDD-ONB-006/007, using the lab's real Store."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest

from .adapters import ReadFailure, fingerprint, make_index, settings
from .reconcile import Store, work


class PagedSource:
    """Test port. A pinned manifest covers every file before prefix filtering."""

    def __init__(self, source, config, revision, files, size=1):
        self.source, self.config = source, config
        self.revision, self.digest, self.total = revision, fingerprint(files), len(files)
        self.calls = Counter()
        self.pages = {}
        items = list(files.items())
        for start in range(0, max(1, len(items)), size):
            end = start + size
            self.pages[start] = dict(source=source, revision=revision, start=start,
                                     entries=items[start:end], next=end if end < self.total else None)

    def read(self, previous=None):
        files = {}
        offset = 0
        while True:
            self.calls["pages"] += 1
            page = self.pages.get(offset)
            if page is None:
                raise ReadFailure(f"missing_page:{offset}")
            if isinstance(page, OSError):
                raise ReadFailure(f"source_unavailable:{offset}") from page
            if not isinstance(page, dict):
                raise ReadFailure(f"invalid_page:{offset}")
            if page.get("source") != self.source or page.get("revision") != self.revision:
                raise ReadFailure(f"snapshot_mismatch:{offset}")
            if (type(page.get("start")) is not int or page["start"] != offset or "next" not in page
                    or not isinstance(page.get("entries"), list)):
                raise ReadFailure(f"invalid_page:{offset}")
            for entry in page["entries"]:
                if (not isinstance(entry, (list, tuple)) or len(entry) != 2
                        or not all(isinstance(field, str) and field for field in entry)):
                    raise ReadFailure(f"invalid_entry:{offset}")
                path, blob = entry
                if path in files:
                    raise ReadFailure(f"duplicate_path:{offset}")
                files[path] = blob
            if page["next"] is None:
                break
            if (type(page["next"]) is not int or page["next"] != len(files)
                    or not offset < len(files) < self.total):
                raise ReadFailure(f"invalid_next:{offset}")
            offset = page["next"]
        if len(files) != self.total or fingerprint(files) != self.digest:
            raise ReadFailure(f"incomplete_snapshot:{offset}")
        return make_index(self.source, self.revision, self.digest, files, None, self.config), None


class PagedRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "work.sqlite"
        self.config = settings(("api/", "lib/"))
        self.source = "synthetic:inventory"
        self.old = {"api/item": "1" * 40, "lib/retired": "2" * 40, "lib/shared": "3" * 40}
        self.new = {"lib/shared": "3" * 40, "api/item": "4" * 40, "lib/added": "5" * 40}

    def store(self):
        return closing(Store(self.db, self.source, self.config))

    def test_recovery_does_not_backfill_missed_changes(self):
        with self.store() as store:
            store.schedule(10, interval=5)
            initial = PagedSource(self.source, self.config, "a" * 40, self.old)
            self.assertEqual(work(store, initial, 10)["status"], "published")
            self.assertEqual(store.current()["files"], self.old)
            good = store.state()
            self.assertTrue(store.schedule(15, interval=5))

        # Keep the attempt evidence separately. Store.error only describes the latest attempt.
        failures = []
        intermediate = {"lib/transient": "6" * 40, "api/item": "7" * 40, "lib/shared": "3" * 40}
        for now, offset, replacement, reason in (
                (15, 1, None, "missing_page:1"),
                (20, 2, None, "missing_page:2"),
                (25, 1, {"revision": "a" * 40}, "snapshot_mismatch:1"),
                (30, 1, OSError(), "source_unavailable:1")):
            candidate = PagedSource(self.source, self.config, "b" * 40, intermediate)
            if isinstance(replacement, dict):
                candidate.pages[offset].update(replacement)
            else:
                candidate.pages[offset] = replacement
            with self.subTest(at=now), self.store() as store:
                result = work(store, candidate, now)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["calls"], {"pages": offset + 1})
                state = store.state()
                self.assertEqual(state["error"], reason)
                self.assertEqual(state["retry_at"], now + 5)
                for field in ("current_id", "checked_at", "cache", "completed"):
                    self.assertEqual(state[field], good[field])
                self.assertEqual(store.current()["files"], self.old)
                self.assertEqual(store.counts()["snapshots"], 1)
                failures.append((now, state["error"], state["checked_at"]))
                self.assertEqual(work(store, candidate, now + 4)["status"], "idle")

        with self.store() as store:
            recovered = PagedSource(self.source, self.config, "c" * 40, self.new, size=2)
            result = work(store, recovered, 35)
            self.assertEqual(result["status"], "published")
            self.assertEqual(result["path_delta"], dict(
                added=["lib/added"], removed=["lib/retired"], changed=["api/item"]))
            self.assertEqual(store.current()["files"], self.new)
            self.assertEqual(store.state()["checked_at"], 35)
            self.assertIsNone(store.state()["error"])
            self.assertEqual(store.counts()["snapshots"], 2)
            observed = [(t, json.loads(body)["revision"]) for t, body in store.db.execute(
                "SELECT observed_at, body FROM observations JOIN snapshots ON snapshot_id=id "
                "ORDER BY sequence")]
            self.assertEqual(observed, [(10, "a" * 40), (35, "c" * 40)])
            observed_times = {t for t, _ in observed}
            unknown = [(t, last) for t, _, last in failures if t not in observed_times]
            self.assertEqual(unknown, [(15, 10), (20, 10), (25, 10), (30, 10)])

    def test_incomplete_or_inconsistent_chain_cannot_bootstrap(self):
        for change, reason in (
                ({"next": None}, "incomplete_snapshot:1"),
                ({"next": 1}, "invalid_next:1"),
                ({"next": 3}, "invalid_next:1"),
                ({"start": 2}, "invalid_page:1"),
                ({"source": "synthetic:elsewhere"}, "snapshot_mismatch:1"),
                ({"entries": [("lib/retired",)]}, "invalid_entry:1"),
                ({"entries": [("api/item", "9" * 40)]}, "duplicate_path:1"),
                ({"entries": [("lib/retired", "9" * 40)]}, "incomplete_snapshot:2")):
            with self.subTest(change=change):
                source = PagedSource(self.source, self.config, "d" * 40, self.old)
                source.pages[1].update(change)
                with self.assertRaises(ReadFailure) as error:
                    source.read()
                self.assertEqual(str(error.exception), reason)

    def test_filter_only_after_complete_read_and_accept_confirmed_empty(self):
        config = settings(("jobs/",))
        files = {"jobs/report": "7" * 40, "src/old": "8" * 40}
        source = PagedSource("synthetic:reports", config, "e" * 40, files)
        last = source.pages.pop(1)
        with self.assertRaisesRegex(ReadFailure, "missing_page:1"):
            source.read()
        source.pages[1] = last
        self.assertEqual(source.read()[0]["files"], {"jobs/report": "7" * 40})
        empty = PagedSource(source.source, config, "f" * 40, {})
        self.assertEqual(empty.read()[0]["files"], {})
