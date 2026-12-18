"""Exercise batch scheduling with real subprocesses, temporary Git and synthetic issue reads."""
import json
import sys
import unittest

from tests import test_issue_dispatch as fixtures
from tools import issue_batch as batch


class OmittedIssueQueue(fixtures.FakeGitHub):
    def __init__(self, item):
        super().__init__([fixtures.ticket(10)])
        self.item = item

    def get_page(self, endpoint):
        if endpoint == fixtures.API_PATH + "/9":
            self.calls.append(endpoint)
            return self.item, False
        return super().get_page(endpoint)


class IssueBatchTests(unittest.TestCase):
    git = fixtures.DispatchTests.git
    config = fixtures.DispatchTests.config

    def setUp(self):
        fixtures.DispatchTests.setUp(self)
        self.paths = {9: fixtures.FIRST_PATH, 11: fixtures.SECOND_PATH,
                      27: "reports/summary.txt", 33: "shared/contracts/model.md", 42: "further/more.conf"}
        for relative in list(self.paths.values())[2:]:
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("committed baseline\n")
        self.git("add", ".")
        self.git("commit", "-qm", "add unrelated layouts")
        self.git("update-ref", fixtures.BASE_REF, "HEAD")
        self.root = self.state_dir / "issue-automation" / "parallel"
        self.scopes = {str(n): [p] for n, p in self.paths.items()}
        self.scopes["10"] = ["gateway"]
        self.rows = [fixtures.ticket(n) for n in (9, 10, 11, 27, 33)]

    def run_tick(self, client=None, cpus=5, mib=4608):
        return batch.run(self.config_path, client=client or fixtures.FakeGitHub(self.rows),
                         cpus=cpus, memory_mib=mib, per_worker_mib=1024, review_mib=1024, editorial_mib=512)

    def test_concurrent_workers_collision_and_next_tick_after_new_arrival(self):
        barrier = self.fixture / "barrier"
        barrier.mkdir()
        worker = fixtures.WORKER_SCRIPT + f"""
import time
folder = Path({str(barrier)!r})
(folder / str(number)).touch()
deadline = time.monotonic() + 12
while len(list(folder.iterdir())) < 3 and time.monotonic() < deadline:
    time.sleep(0.05)
assert len(list(folder.iterdir())) >= 3
"""
        config = self.config(self.scopes, coordinator_argv=[sys.executable, "-c", worker, "{prompt}",
                                                            str(self.source), json.dumps(self.paths)])
        result = self.run_tick()
        self.assertEqual(result["status"], "recorded", result)
        self.assertEqual(set(result["results"]), {9, 11, 27})
        self.assertEqual(result["deferred"], {10: "scope_conflict", 33: "resource_budget"})
        self.assertTrue(all(item["dispatch_review"]["review_state"] == "pending"
                            for item in result["results"].values()))
        self.assertEqual(batch.automation.run(config, client=fixtures.FakeGitHub(self.rows))["reason"],
                         "parallel_scheduler_state")
        state = self.root / "9" / "runner/state.json"
        before = state.read_bytes()
        self.rows.append(fixtures.ticket(42))
        self.assertEqual(set(self.run_tick()["results"]), {33, 42})
        self.assertEqual(self.run_tick()["status"], "skipped")
        self.assertEqual(before, state.read_bytes())
        self.assertEqual(self.git("status", "--porcelain"), "")
        (self.root / "11/terminal.json").unlink()
        with self.assertRaisesRegex(ValueError, "supervision uncertain"):
            self.run_tick()

    def test_missing_from_queue_requires_exact_closed_issue_before_releasing_paths(self):
        self.config(self.scopes, worker_paths={**self.paths, 10: fixtures.FIRST_PATH})
        first = self.run_tick(fixtures.FakeGitHub([fixtures.ticket(9)]))
        self.assertEqual(first["status"], "recorded", first)
        closed = fixtures.ticket(9, state="closed")
        for change in ({"state": "open"}, {"id": 9191}, {"number": 8},
                       {"repository_url": "https://api.github.com/repos/other/project"}, {"pull_request": {}}):
            with self.subTest(change=change):
                queue = OmittedIssueQueue({**closed, **change})
                result = self.run_tick(queue)
                self.assertEqual(result["deferred"], {10: "scope_conflict"})
                self.assertIn(fixtures.API_PATH + "/9", queue.calls)
                self.assertFalse((self.root / "10").exists())
        verified = self.run_tick(OmittedIssueQueue(closed))
        self.assertEqual(verified["results"][10]["status"], "succeeded", verified)

    def test_timeout_open_dependency_and_isolated_receipts(self):
        worker = fixtures.WORKER_SCRIPT + "\nif number == 9:\n    import time\n    time.sleep(20)\n"
        config = self.config(self.scopes, coordinator_argv=[sys.executable, "-c", worker, "{prompt}",
                                                           str(self.source), json.dumps(self.paths)],
                             dispatch_timeout_seconds=3)
        client = fixtures.FakeGitHub(self.rows, blockers={11: [fixtures.related_ticket(89, "open")]})
        result = self.run_tick(client, mib=3584)
        self.assertEqual(result["status"], "partial", result)
        self.assertEqual(result["results"][9]["status"], "failed")
        self.assertEqual(result["results"][27]["status"], "succeeded")
        self.assertEqual(result["deferred"][11], "prerequisites_or_scope")
        state = self.root / "9/runner/state.json"
        prior = state.read_bytes()
        self.assertEqual(json.loads(prior)["tasks"]["issue-9"]["command_result"]["outcome"], "timeout")
        for dry_run in (True, False):
            duplicate = batch.automation.run(config, dry_run=dry_run, client=client)
            self.assertEqual(duplicate["reason"], "parallel_scheduler_state")
            self.assertFalse((self.state_dir / "runner/state.json").exists())
        self.assertEqual(set(self.run_tick(client)["results"]), {33})
        self.assertEqual(state.read_bytes(), prior)

    def test_no_launch_on_insufficient_resources_or_busy_scheduler(self):
        self.config(self.scopes, worker_paths=self.paths)
        for cpu, memory in [(0, 2048), (3, 512), (True, 3072), (2, None), (2, 6144), (4, 2500)]:
            self.assertEqual(self.run_tick(cpus=cpu, mib=memory)["reason"], "resource_budget_unavailable")
        self.assertFalse(self.root.exists())
        with batch.runner.CoordinatorLock(self.root.parent), self.assertRaisesRegex(ValueError, "already running"):
            self.run_tick()

    def test_missing_provenance_and_foreign_repository_cannot_select_a_worker(self):
        self.config(self.scopes, worker_paths=self.paths)
        for repo in (None, "https://api.github.com/repos/another/project"):
            client = fixtures.FakeGitHub([fixtures.ticket(9, repository_url=repo)])
            with self.assertRaisesRegex(ValueError, "unverified issue repository"):
                self.run_tick(client)
        self.assertFalse((self.root / "9").exists())

    def test_changed_queue_on_fresh_worker_read_never_runs_new_identity(self):
        self.config(self.scopes, worker_paths=self.paths)
        client = fixtures.FakeGitHub(self.rows, [fixtures.ticket(9, body="different task")])
        result = self.run_tick(client, cpus=3)
        self.assertEqual(result["results"][9]["reason"], "batch_candidate_changed")
        self.assertFalse((self.root / "9/runner/state.json").exists())
