import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from .adapters import GitHub, LocalGit, settings
from .fixtures import Repository
from .receiver import MAX_BODY, FIXTURE_KEY, accept, server, signed
from .reconcile import IntakeRejected, Store, work


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = Repository(self.root / "source")
        self.config = settings()
        self.database = self.root / "work.sqlite"
        self.source = LocalGit(self.repo.path, "fixture/community", config=self.config)
        self.store = Store(self.database, self.source.source, self.config)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.store.close)

    def body(self, after="deliberately-untrusted", ref="refs/heads/main", repository="fixture/community"):
        return json.dumps({"repository": {"full_name": repository}, "ref": ref, "after": after}).encode()

    def accept(self, delivery="delivery", body=None):
        body = self.body() if body is None else body
        return accept(self.store, body, signed(body, delivery), "fixture/community", "refs/heads/main", FIXTURE_KEY)

    def check_current(self, revision):
        current = self.store.current()
        self.assertEqual(current["revision"], revision)
        self.assertEqual(current["files"], self.repo.expected[revision])
        self.assertGreater(len(current["files"]), 0)

    def bootstrap(self):
        self.assertTrue(self.store.schedule(0, 5))
        self.assertEqual(work(self.store, self.source, 0)["status"], "published")
        self.check_current(self.repo.initial)

    def test_H01_H02_bootstrap_and_skip_unchanged_analysis(self):
        self.bootstrap()
        self.assertFalse(self.store.schedule(4, 5))
        self.assertTrue(self.store.schedule(5, 5))
        result = work(self.store, self.source, 5)
        self.assertEqual(result["index_builds"], 0)
        self.assertEqual(self.source.calls, {"checks": 2, "trees": 1})
        self.assertEqual(self.store.counts()["snapshots"], 1)
        self.assertEqual(self.store.state()["checked_at"], 5)

    def test_H03_H05_payload_is_hint_duplicate_and_old_notification(self):
        self.bootstrap()
        latest = self.repo.commit({"services/posts/PostService.java": "class PostService { void create() {} }\n"})
        self.assertEqual(self.accept("new", self.body(self.repo.initial)), "accepted")
        self.assertEqual(self.accept("new", self.body(self.repo.initial)), "duplicate")
        self.assertEqual(work(self.store, self.source, 1)["status"], "published")
        self.check_current(latest)
        self.accept("late", self.body(self.repo.initial))
        work(self.store, self.source, 2)
        self.check_current(latest)
        with self.assertRaises(IntakeRejected) as error:
            self.accept("new", self.body("conflicting-body"))
        self.assertEqual(error.exception.status, 409)

    def test_H04_H06_lost_event_rename_delete_and_history(self):
        self.bootstrap()
        renamed = self.repo.commit({"services/comments/ReplyService.java": "class ReplyService {}\n"},
                                   ("services/comments/CommentService.java",))
        self.assertFalse(self.store.schedule(4, 5))
        self.check_current(self.repo.initial)
        self.store.schedule(5, 5)
        result = work(self.store, self.source, 5)
        self.assertEqual(result["path_delta"], {"added": ["services/comments/ReplyService.java"],
                                             "removed": ["services/comments/CommentService.java"], "changed": []})
        self.check_current(renamed)
        self.assertNotIn("services/comments/CommentService.java", self.store.current()["files"])
        self.assertEqual(self.store.counts()["snapshots"], 2)
        older = [json.loads(r[0]) for r in self.store.db.execute("SELECT body FROM snapshots")
                 if json.loads(r[0])["revision"] == self.repo.initial]
        self.assertEqual(older[0]["files"], self.repo.expected[self.repo.initial])

    def test_H07_actual_git_unavailability_preserves_success_and_recovers(self):
        self.bootstrap()
        self.store.request()
        self.repo.path.rename(self.root / "offline")
        self.assertEqual(work(self.store, self.source, 1)["status"], "failed")
        self.assertEqual(self.store.state()["checked_at"], 0)
        self.assertEqual(work(self.store, self.source, 5)["status"], "idle")
        (self.root / "offline").rename(self.repo.path)
        self.assertEqual(work(self.store, self.source, 6)["status"], "published")
        self.assertIsNone(self.store.state()["error"])

    def test_H08_real_process_exit_and_transaction_recovery(self):
        for point in ("after_claim", "during_publish"):
            with self.subTest(point=point):
                database = self.root / (point + ".sqlite")
                with_store = Store(database, self.source.source, self.config)
                try:
                    with_store.request("received", "synthetic-digest")
                    result = subprocess.run([sys.executable, "-m", "experiments.reconciliation_lab.worker",
                                             "--database", str(database), "--git", str(self.repo.path),
                                             "--now", "0", "--crash", point], capture_output=True, timeout=20)
                    self.assertEqual(result.returncode, 17, result.stderr)
                    self.assertIsNone(with_store.current())
                    self.assertEqual(with_store.counts()["snapshots"], 0)
                    self.assertEqual(with_store.state()["completed"], 0)
                    self.assertEqual(work(with_store, self.source, 29)["status"], "idle")
                    self.assertEqual(work(with_store, self.source, 31)["status"], "published")
                    self.assertEqual(with_store.current()["files"], self.repo.expected[self.repo.initial])
                    self.assertEqual(with_store.db.execute("SELECT done FROM receipts").fetchone()[0], 1)
                finally:
                    with_store.close()

    def test_H09_two_workers_lease_fencing_and_arrivals_during_work(self):
        other = Store(self.database, self.source.source, self.config)
        self.addCleanup(other.close)
        self.store.request()
        first = self.store.claim(0)
        self.assertIsNone(other.claim(1))
        old, _ = self.source.read()
        newest = self.repo.commit({"services/posts/PostRepository.java": "class PostRepository {}\n"})
        self.store.request("during-work", "digest")
        second = other.claim(31)
        updated, _ = self.source.read()
        self.assertTrue(other.publish(second, updated, None, 32))
        self.assertFalse(self.store.publish(first, old, None, 33))
        self.check_current(newest)
        self.assertEqual(self.store.state()["completed"], 2)

    def test_H09_new_request_does_not_disappear_at_publication(self):
        self.store.request()
        claim = self.store.claim(0)
        snapshot, _ = self.source.read()
        self.store.request("while-reading", "digest")
        self.assertTrue(self.store.publish(claim, snapshot, None, 1))
        self.assertEqual(self.store.state()["completed"], 1)
        self.assertEqual(self.store.state()["requested"], 2)
        self.assertEqual(work(self.store, self.source, 2)["status"], "published")
        self.assertEqual(self.store.state()["completed"], 2)

    def test_H10_revoke_prevents_pending_and_inflight_publication(self):
        self.bootstrap()
        self.accept()
        claim = self.store.claim(1)
        self.repo.commit({"services/posts/Secret.java": "class Secret {}\n"})
        snapshot, _ = self.source.read()
        self.store.revoke()
        self.assertFalse(self.store.publish(claim, snapshot, None, 2))
        self.assertIsNone(self.store.claim(32))
        self.assertFalse(self.store.schedule(40, 5))
        with self.assertRaises(IntakeRejected):
            self.accept("another")
        self.check_current(self.repo.initial)

    def test_H11_coalescing_capacity_and_successful_receipts(self):
        self.store.capacity = 3
        for i in range(3):
            self.accept(str(i))
        self.assertEqual(self.accept("0"), "duplicate")
        with self.assertRaises(IntakeRejected) as error:
            self.accept("overflow")
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(self.store.state()["requested"], 3)
        result = work(self.store, self.source, 0)
        self.assertEqual(result["calls"]["checks"], 1)
        self.assertEqual(self.store.db.execute("SELECT SUM(done) FROM receipts").fetchone()[0], 3)
        self.assertEqual(self.accept("after-drain"), "accepted")

    def test_H12_untrusted_inputs_do_not_schedule_work(self):
        body = self.body()
        with self.assertRaises(IntakeRejected):
            accept(self.store, body, {}, "fixture/community", "refs/heads/main", FIXTURE_KEY)
        with self.assertRaises(IntakeRejected):
            accept(self.store, body, {"X-Hub-Signature-256": "한글"}, "fixture/community", "refs/heads/main", FIXTURE_KEY)
        self.assertEqual(self.accept(body=self.body(ref="refs/heads/other")), "ignored_target")
        self.assertEqual(self.accept(body=self.body(repository="other/repo")), "ignored_target")
        with self.assertRaises(IntakeRejected):
            self.accept(body=b"x" * (MAX_BODY + 1))
        self.assertEqual(self.store.state()["requested"], 0)
        self.assertEqual(self.store.counts()["receipts"], 0)

    def test_H13_rollback_and_analysis_configuration_are_versioned(self):
        self.bootstrap()
        self.repo.commit({"services/posts/PostRepository.java": "class PostRepository {}\n"})
        self.store.request()
        work(self.store, self.source, 1)
        self.repo.git("update-ref", "refs/heads/main", self.repo.initial)
        self.store.request()
        work(self.store, self.source, 2)
        self.check_current(self.repo.initial)
        self.assertEqual(self.store.counts(), {"receipts": 0, "snapshots": 2, "observations": 3})
        changed = settings(("services/posts/",), analyzer="git-file-index/2-experiment")
        self.store.reconfigure(changed)
        other = Store(self.database, self.source.source, changed)
        self.addCleanup(other.close)
        other.request()
        result = work(other, LocalGit(self.repo.path, "fixture/community", config=changed), 3)
        self.assertEqual(result["index_builds"], 1)
        self.assertEqual(other.counts()["snapshots"], 3)
        self.assertEqual(set(other.current()["files"]), {"services/posts/PostController.java", "services/posts/PostService.java"})

    def test_source_namespace_and_inconsistent_immutable_snapshot_rejected(self):
        self.bootstrap()
        with self.assertRaises(ValueError):
            Store(self.database, "other/source", self.config)
        self.store.request()
        claim = self.store.claim(1)
        snapshot = self.store.current()
        snapshot["files"]["services/posts/PostController.java"] = "f" * 40
        with self.assertRaises(ValueError):
            self.store.publish(claim, snapshot, None, 1)
        self.check_current(self.repo.initial)

    def test_loopback_http_ack_is_durable_and_recovers_in_worker(self):
        receiver = server(lambda: Store(self.database, self.source.source, self.config, capacity=1), "fixture/community")
        thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        try:
            body = self.body()
            request = urllib.request.Request("http://127.0.0.1:%d/webhook" % receiver.server_port,
                                             data=body, headers=signed(body, "over-http"))
            with urllib.request.urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 202)
            overflow = urllib.request.Request("http://127.0.0.1:%d/webhook" % receiver.server_port,
                                              data=body, headers=signed(body, "overflow"))
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(overflow, timeout=5)
            self.assertEqual(error.exception.code, 503)
            self.assertEqual(self.store.counts()["receipts"], 1)
            self.assertIsNone(self.store.current())
            self.assertEqual(work(self.store, self.source, 0)["status"], "published")
            self.check_current(self.repo.initial)
        finally:
            receiver.shutdown()
            receiver.server_close()
            thread.join(timeout=5)

    def test_H09_real_concurrent_worker_processes_claim_once(self):
        self.accept("race")
        command = [sys.executable, "-m", "experiments.reconciliation_lab.worker", "--database", str(self.database),
                   "--git", str(self.repo.path), "--now", "0"]
        children = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    for _ in range(2)]
        results = []
        for child in children:
            out, err = child.communicate(timeout=20)
            self.assertEqual(child.returncode, 0, err)
            results.append(json.loads(out))
        self.assertEqual(sorted(r["status"] for r in results), ["idle", "published"])
        self.check_current(self.repo.initial)
        self.assertEqual(self.store.counts()["snapshots"], 1)

    def test_H09_intake_is_available_while_source_read_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        failures = []
        parent = self

        class Blocked(LocalGit):
            def read(self, previous=None):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test source gate timed out")
                return super().read(previous)

        def worker():
            connection = Store(parent.database, parent.source.source, parent.config)
            try:
                work(connection, Blocked(parent.repo.path, "fixture/community"), 0)
            except BaseException as error:
                failures.append(error)
            finally:
                connection.close()

        self.store.request()
        thread = threading.Thread(target=worker)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.accept("while-blocked"), "accepted")
        finally:
            release.set()
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])
        self.assertLess(self.store.state()["completed"], self.store.state()["requested"])

    def test_H13_reconfiguration_fences_running_old_analyzer(self):
        self.store.request()
        claim = self.store.claim(0)
        snapshot, _ = self.source.read()
        self.store.reconfigure(settings(("services/posts/",)))
        self.assertFalse(self.store.publish(claim, snapshot, None, 1))
        with self.assertRaises(ValueError):
            Store(self.database, self.source.source, self.config)

    def test_H14_github_conditional_reads_partial_tree_and_retry_after(self):
        responses = {"revision": "a" * 40, "tree": "b" * 40, "truncated": False, "status": 200}
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                seen.append(dict(handler.headers))
                if responses["status"] != 200:
                    handler.send_response(responses["status"])
                    handler.send_header("Retry-After", "120")
                    handler.end_headers()
                    return
                etag = '"' + responses["revision"] + '"'
                if "/commits/" in handler.path and handler.headers.get("If-None-Match") == etag:
                    handler.send_response(304)
                    handler.end_headers()
                    return
                if "/commits/" in handler.path:
                    body = {"sha": responses["revision"], "commit": {"tree": {"sha": responses["tree"]},
                            "committer": {"date": "2026-11-12T00:00:00Z"}}}
                else:
                    body = {"sha": responses["tree"], "truncated": responses["truncated"],
                            "tree": [{"path": "services/posts/PostService.java", "sha": "c" * 40,
                                      "type": "blob", "mode": "100644"}]}
                raw = json.dumps(body).encode()
                handler.send_response(200)
                handler.send_header("ETag", etag)
                handler.send_header("Content-Length", str(len(raw)))
                handler.end_headers()
                handler.wfile.write(raw)

            def log_message(handler, *args):
                pass

        api = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=api.serve_forever, daemon=True)
        thread.start()
        source = GitHub("fixture/community", origin="http://127.0.0.1:%d" % api.server_port)
        store = Store(self.root / "github.sqlite", source.source, self.config)
        try:
            store.request()
            self.assertEqual(work(store, source, 0)["status"], "published")
            store.request()
            self.assertEqual(work(store, source, 1)["index_builds"], 0)
            self.assertEqual(source.calls["not_modified"], 1)
            responses.update(revision="d" * 40, truncated=True)
            store.request()
            self.assertEqual(work(store, source, 2)["error"], "incomplete_tree")
            self.assertEqual(store.current()["revision"], "a" * 40)
            self.assertEqual(store.state()["checked_at"], 1)
            self.assertEqual(json.loads(store.state()["cache"])["etag"], '"' + "a" * 40 + '"')
            responses["truncated"] = False
            self.assertEqual(work(store, source, 7)["status"], "published")
            self.assertEqual(store.current()["revision"], "d" * 40)
            responses["status"] = 429
            store.request()
            self.assertEqual(work(store, source, 8)["retry_after"], 120)
            self.assertEqual(work(store, source, 127)["status"], "idle")
            self.assertEqual(store.state()["checked_at"], 7)
            self.assertEqual(seen[0]["X-Github-Api-Version"], "2026-03-10")
        finally:
            store.close()
            api.shutdown()
            api.server_close()
            thread.join(timeout=5)


class GitHubRetryTests(unittest.TestCase):
    @staticmethod
    def response(body, etag=None):
        response = io.BytesIO(json.dumps(body).encode())
        response.headers = {"ETag": etag}
        return response

    @staticmethod
    def failure(status, headers, message="synthetic failure"):
        response_headers = Message()
        for name, value in headers.items():
            response_headers[name] = value
        body = io.BytesIO(json.dumps({"message": message}).encode())
        return urllib.error.HTTPError("https://api.github.com/synthetic", status, "failed", response_headers, body)

    def snapshot_responses(self, revision, tree, path):
        return [self.response({"sha": revision, "commit": {"tree": {"sha": tree},
                              "committer": {"date": "2026-11-12T00:00:00Z"}}}, '"' + revision + '"'),
                self.response({"sha": tree, "truncated": False, "tree": [
                    {"path": path, "sha": "c" * 40, "type": "blob", "mode": "100644"}]})]

    def test_access_failure_holds_durable_work_until_explicit_resume(self):
        cases = (
            (401, "authentication_failed", {"Retry-After": "120"}, "synthetic failure",
             "org/metrics", "release/v3", "collectors/metrics.py"),
            (403, "access_denied", {"X-RateLimit-Remaining": "41", "X-RateLimit-Reset": "220"}, "synthetic failure",
             "group/inventory", "next", "domains/assets/index.kt"),
            (403, "access_denied", {"Retry-After": "120"}, "Resource not accessible by integration",
             "team/data", "release/201", "transforms/quantity.sql"),
            (403, "access_denied", {"Retry-After": "120"}, "Resource not accessible by personal access token",
             "platform/jobs", "nightly", "models/steps.py"),
            (403, "access_denied", {"X-GitHub-SSO": "required; url=https://example.invalid/sso",
                                   "X-RateLimit-Remaining": "0"}, "synthetic failure",
             "acme/search", "preview", "lib/engine.rs"),
        )
        for status, reason, headers, message, repository, ref, path in cases:
            with self.subTest(status=status, repository=repository), tempfile.TemporaryDirectory() as directory:
                config = settings((path.split("/")[0] + "/",))
                source = GitHub(repository, ref=ref, config=config)
                database = Path(directory) / "github.sqlite"
                before = self.snapshot_responses("a" * 40, "b" * 40, path)
                after = self.snapshot_responses("d" * 40, "e" * 40, path)
                # The denied tree has a new commit ETag that must never replace the confirmed cache.
                denied = [self.failure(status, headers, message)]
                if status == 403:
                    denied.insert(0, self.snapshot_responses("d" * 40, "e" * 40, path)[0])
                with patch("urllib.request.OpenerDirector.open", side_effect=before + denied + after) as http:
                    store = Store(database, source.source, config)
                    try:
                        store.request()
                        self.assertEqual(work(store, source, 0)["status"], "published")
                        confirmed = store.current()
                        cache = store.state()["cache"]
                        store.request()
                        failed = work(store, source, 1)
                        self.assertEqual((failed["status"], failed["error"], failed["retry_after"]),
                                         ("failed", reason, None))
                    finally:
                        store.close()

                    store = Store(database, source.source, config)
                    try:
                        self.assertEqual(store.state()["access_blocked"], 1)
                        self.assertEqual(store.state()["error"], reason)
                        request_count = http.call_count
                        self.assertTrue(store.schedule(2, interval=10))
                        self.assertEqual(store.request("new-hint", "synthetic"), "accepted")
                        for now in (2, 62, 122, 10_000):
                            self.assertEqual(work(store, source, now)["status"], "idle")
                        self.assertEqual(http.call_count, request_count)
                        self.assertEqual(store.current(), confirmed)
                        self.assertEqual(confirmed["files"], {path: "c" * 40})
                        self.assertEqual(store.state()["checked_at"], 0)
                        self.assertEqual(store.state()["cache"], cache)
                        self.assertEqual(store.state()["completed"], 1)
                        self.assertTrue(store.resume_access())
                        self.assertFalse(store.resume_access())
                        self.assertEqual(store.state()["error"], reason)
                        self.assertEqual(work(store, source, 10_001)["status"], "published")
                        self.assertEqual(http.call_count, request_count + 2)
                        self.assertEqual(http.call_args_list[-2].args[0].get_header("If-none-match"),
                                         '"' + "a" * 40 + '"')
                        self.assertEqual(store.current()["revision"], "d" * 40)
                        self.assertEqual(store.state()["completed"], store.state()["requested"])
                        self.assertIsNone(store.state()["error"])
                    finally:
                        store.close()

    def test_expired_current_claim_persists_access_hold_until_resume(self):
        cases = ((401, "authentication_failed", "shop/catalog", "src/product.ts"),
                 (403, "access_denied", "science/weather", "lib/forecast.rs"))
        for status, error, repo, path in cases:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                source = GitHub(repo, config=settings((path.split("/")[0] + "/",)))
                database = Path(directory) / "work.sqlite"
                replies = self.snapshot_responses("a" * 40, "b" * 40, path)
                replies += [self.failure(status, {})]
                replies += self.snapshot_responses("d" * 40, "e" * 40, path)
                with patch("urllib.request.OpenerDirector.open", side_effect=replies) as http:
                    with closing(Store(database, source.source, source.config)) as store:
                        store.request()
                        self.assertEqual(work(store, source, 0)["status"], "published")
                        confirmed = store.current()
                        last_good = store.state()
                        store.request("late-hint", "synthetic")
                        failed = work(store, source, 11, clock=lambda: 42)
                        self.assertEqual((failed["status"], failed["error"], failed["retry_after"]),
                                         ("failed", error, None))
                    with closing(Store(database, source.source, source.config)) as store:
                        state = store.state()
                        self.assertEqual((state["access_blocked"], state["error"], state["retry_at"]),
                                         (1, error, 0))
                        self.assertEqual((state["token"], state["lease_until"]), (None, 0))
                        for key in ("current_id", "cache", "checked_at", "completed"):
                            self.assertEqual(state[key], last_good[key], key)
                        self.assertEqual(store.current(), confirmed)
                        self.assertEqual(work(store, source, 43)["status"], "idle")
                        self.assertEqual(work(store, source, 100)["status"], "idle")
                        self.assertEqual(http.call_count, 3)
                        self.assertTrue(store.resume_access())
                        self.assertEqual(work(store, source, 101)["status"], "published")
                        self.assertEqual(http.call_count, 5)
                        self.assertEqual(http.call_args_list[-2].args[0].get_header("If-none-match"),
                                         '"' + "a" * 40 + '"')
                        self.assertEqual(store.current()["revision"], "d" * 40)
                        self.assertEqual(store.state()["completed"], state["requested"])

    def test_late_access_failure_is_fenced_after_claim_or_authority_changes(self):
        for change in ("new_claim", "revoke", "reconfigure"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                source = GitHub("example/extensions", config=settings(("modules/",)))
                database = Path(directory) / "work.sqlite"
                with closing(Store(database, source.source, source.config)) as store, \
                        closing(Store(database, source.source, source.config)) as other:
                    store.request()
                    replies = self.snapshot_responses("a" * 40, "b" * 40, "modules/parser.rb")
                    with patch("urllib.request.OpenerDirector.open", side_effect=replies):
                        self.assertEqual(work(store, source, 0)["status"], "published")
                    confirmed = store.current()
                    store.request()
                    state_after_change = {}

                    def fail_after_change(_request, timeout):
                        if change == "new_claim":
                            self.assertIsNotNone(other.claim(41))
                        elif change == "revoke":
                            other.revoke()
                        else:
                            other.reconfigure(settings(("engines/",)))
                        state_after_change.update(other.state())
                        raise self.failure(403, {})

                    with patch("urllib.request.OpenerDirector.open", side_effect=fail_after_change):
                        result = work(store, source, 11, clock=lambda: 42)
                    self.assertEqual(store.state(), state_after_change)
                    self.assertEqual(store.current(), confirmed)
                    self.assertEqual(result["status"], "fenced")
                    self.assertNotIn("retry_after", result)

    def test_expired_claim_still_fences_success_and_timed_failure(self):
        for outcome in ("success", "rate_limit"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                source = GitHub("public/reader", config=settings(("src/",)))
                with closing(Store(Path(directory) / "work.sqlite", source.source, source.config)) as store:
                    store.request()
                    if outcome == "success":
                        replies = self.snapshot_responses("a" * 40, "b" * 40, "src/importer.ts")
                    else:
                        replies = [self.failure(429, {"Retry-After": "120"})]
                    with patch("urllib.request.OpenerDirector.open", side_effect=replies):
                        result = work(store, source, 11, clock=lambda: 41)
                    state = store.state()
                    self.assertEqual((state["completed"], state["access_blocked"], state["retry_at"]), (0, 0, 0))
                    self.assertIsNone(state["error"])
                    self.assertIsNone(store.current())
                    self.assertEqual(result["status"], "fenced")
                    self.assertNotIn("retry_after", result)

    def test_rate_limit_signals_keep_timed_retry(self):
        cases = (
            (429, {"Retry-After": "120"}, "synthetic failure", 120),
            (403, {"Retry-After": "120"}, "synthetic failure", 120),
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "220"}, "synthetic failure", 120),
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "unknown"}, "synthetic failure", 60),
            (403, {}, "You have exceeded a secondary rate limit. Synthetic message.", 60),
        )
        source = GitHub("team/platform", config=settings(("engines/",)))
        for status, headers, message, delay in cases:
            with self.subTest(status=status, headers=headers), tempfile.TemporaryDirectory() as directory:
                store = Store(Path(directory) / "rate.sqlite", source.source, source.config)
                try:
                    replies = [self.failure(status, headers, message)]
                    replies += self.snapshot_responses("a" * 40, "b" * 40, "engines/runtime.go")
                    with patch("urllib.request.OpenerDirector.open", side_effect=replies) as http, \
                            patch("experiments.reconciliation_lab.adapters.time.time", return_value=100):
                        store.request()
                        result = work(store, source, 100)
                        self.assertEqual((result["status"], result["error"], result["retry_after"]),
                                         ("failed", "http_" + str(status), delay))
                        self.assertEqual(store.state()["access_blocked"], 0)
                        self.assertFalse(store.resume_access())
                        self.assertIsNone(store.current())
                        self.assertEqual(work(store, source, 100 + delay - 1)["status"], "idle")
                        self.assertEqual(http.call_count, 1)
                        self.assertEqual(work(store, source, 100 + delay)["status"], "published")
                        self.assertEqual(http.call_count, 3)
                finally:
                    store.close()


if __name__ == "__main__":
    unittest.main()
