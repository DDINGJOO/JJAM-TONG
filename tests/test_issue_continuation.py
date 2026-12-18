"""Synthetic idle queues and PM receipts, using the real dispatch handoff writer."""

import hashlib
import json
import subprocess
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_issue_dispatch as fixtures
from tools import issue_continuation as gate

automation = fixtures.automation


class QueueReadFailureTests(unittest.TestCase):
    def observe(self, result, limit=1024):
        client = automation.GhClient.__new__(automation.GhClient)
        client.token, client.max_bytes = "synthetic", limit
        with patch.object(automation.subprocess, "run", side_effect=[result]) as run:
            try:
                client.get_page("/example")
            finally:
                self.assertEqual(1, run.call_count)

    def test_temporary_get_failures_are_distinct(self):
        for response in (subprocess.TimeoutExpired("gh", 20),
                         subprocess.CompletedProcess([], 1, b"HTTP/2 503 Unavailable\r\n\r\n{}"),
                         subprocess.CompletedProcess([], 1, b"", b"error connecting to api.github.com")):
            with self.subTest(response=response), self.assertRaises(automation.TemporaryGitHubRead):
                self.observe(response)

    def test_denial_limits_and_bad_responses_cannot_trigger_retry(self):
        for data, err in ((b"HTTP/2 403 Denied\n\n{}", b"error connecting to api.github.com"),
                          (b"HTTP/2 429 Limit\n\n{}", b""), (b"", b"unclassified"),
                          (b"HTTP/2 503\n\n" + b"x"*1024, b""), (b"HTTP/2 200\n\ninvalid", b"")):
            with self.subTest(data=data[:20]), self.assertRaises(ValueError) as failure:
                self.observe(subprocess.CompletedProcess([], int(b"200" not in data), data, err))
            self.assertNotIsInstance(failure.exception, automation.TemporaryGitHubRead)


class ContinuationTests(unittest.TestCase):
    git = fixtures.DispatchTests.git
    config = fixtures.DispatchTests.config

    def setUp(self):
        fixtures.DispatchTests.setUp(self)
        self.profile = self.config(roadmap_root_issue_numbers=[921])
        self.outer = self.state_dir / "issue-automation"
        self.home = self.source / ".local" / "separate reviewer"
        self.queue = [fixtures.roadmap_ticket(921, "backlog", kind="epic", children=1),
                      fixtures.roadmap_ticket(302, "backlog", parent=921)]
        result = automation.run(self.profile, client=fixtures.FakeGitHub(self.queue))
        self.handoff = Path(result["pm_review"]["path"])
        self.identity = self.handoff.stem
        self.review = self.home / "pm-reviews" / (self.identity + ".md")
        self.ack = self.home / "pm-acknowledged" / self.handoff.name
        for path in (self.review, self.ack):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.acknowledge(b"Planning notes; no new authority.")

    def acknowledge(self, review):
        self.review.write_bytes(review)
        self.ack.write_text(json.dumps({"id": self.identity, "review_sha256": hashlib.sha256(review).hexdigest()}))

    def check(self, *observations):
        return gate.precheck(self.config_path, self.home, client=fixtures.FakeGitHub(*(observations or [self.queue])))

    def test_failure_stage_is_safe_and_transient_read_never_approves(self):
        with patch.object(gate, "_observe", side_effect=automation.TemporaryGitHubRead("private")):
            self.assertEqual(self.check(), {"status": "skipped", "reason": "github_read_transient"})
        with patch.object(gate, "_observe", side_effect=ValueError("private")):
            self.assertEqual(self.check(), {"status": "invalid", "reason": "queue_unverified"})
        self.review.write_text("changed")
        self.assertEqual(self.check(), {"status": "invalid", "reason": "review_unverified"})

    def test_current_ack_is_advisory_only_and_repeat_is_read_only(self):
        def snapshot():
            return {path: path.read_bytes() for path in self.source.rglob("*") if path.is_file()}

        before = snapshot()
        with patch.object(automation.runner, "run") as runner:
            result = self.check()
            self.assertEqual(result["status"], "planning_only")
            self.assertEqual(result["handoff_id"], self.identity)
            self.assertEqual(result["dispatch_audit"]["status"], "empty")
            self.assertEqual(self.check(), result)
            runner.assert_not_called()
        self.assertEqual(snapshot(), before)
        self.assertNotIn(str(self.fixture), json.dumps(result))

    def test_missing_ack_changed_review_and_incompatible_receipt(self):
        self.ack.unlink()
        self.assertEqual(self.check()["status"], "skipped")
        self.acknowledge(b"  \n")
        self.assertEqual(self.check()["status"], "invalid")
        self.acknowledge(b"old review")
        self.review.write_text("different")
        self.assertEqual(self.check()["status"], "invalid")
        self.acknowledge(b"current")
        self.ack.write_text(json.dumps(dict(json.loads(self.ack.read_bytes()), verdict="approved")))
        self.assertEqual(self.check()["status"], "invalid")

    def test_active_owner_changed_queue_and_new_ready_work_skip(self):
        with automation.runner.CoordinatorLock(self.outer):
            self.assertEqual(self.check()["status"], "skipped")
        with automation.runner.CoordinatorLock(self.state_dir / "runner"):
            self.assertEqual(self.check()["status"], "skipped")
        self.assertEqual(self.check([fixtures.ticket(fixtures.FIRST)])["status"], "skipped")
        revised = [self.queue[0], dict(self.queue[1], title="new scope")]
        self.assertEqual(self.check(revised)["status"], "skipped")
        self.assertEqual(self.check(self.queue, revised)["status"], "skipped")

    def test_changed_files_and_lock_during_audit_are_never_ready(self):
        audit = automation.audit_dispatch

        def mutate(path):
            result = audit(path)
            self.acknowledge(b"new review")
            return result

        with patch.object(automation, "audit_dispatch", side_effect=mutate):
            self.assertNotEqual(self.check()["status"], "planning_only")
        with patch.object(gate, "_busy", side_effect=[False, True]):
            self.assertEqual(self.check()["status"], "skipped")
        self.handoff.write_bytes(self.handoff.read_bytes().replace(b"scope_not_approved", b"different"))
        self.assertEqual(self.check()["status"], "invalid")

    def test_read_failures_and_recovery_are_not_planning_authority(self):
        with patch.object(automation, "_check_queue", side_effect=ValueError("private details")):
            result = self.check()
            self.assertEqual(result["status"], "invalid")
            self.assertNotIn("private", json.dumps(result))
        for reason in ("recovery_required", "dispatch_recovery_required"):
            decision = {"status": "skipped", "reason": reason, "roadmap": {}}
            with patch.object(automation, "_check_queue", return_value=(decision, self.queue, None)):
                self.assertEqual(self.check()["status"], "skipped")

    def test_review_symlinks_and_changed_profile_stop_planning(self):
        original = self.review.with_suffix(".original")
        self.review.rename(original)
        self.review.symlink_to(original)
        self.assertEqual(self.check()["status"], "invalid")
        self.review.unlink()
        original.rename(self.review)
        audit = automation.audit_dispatch

        def change_profile(path):
            self.config_path.write_bytes(self.config_path.read_bytes() + b"\n")
            return audit(path)

        with patch.object(automation, "audit_dispatch", side_effect=change_profile):
            self.assertEqual(self.check()["status"], "skipped")
