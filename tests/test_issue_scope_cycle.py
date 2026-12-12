"""Exercise the scope preflight against a local Git repo and synthetic GitHub reads."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, local
import time
import unittest
from unittest.mock import patch

from tests.test_issue_dispatch import BASE_REF, FIRST, FIRST_PATH, SECOND, SECOND_PATH
from tests.test_issue_dispatch import FakeGitHub, related_ticket, roadmap_ticket
from tools import issue_scope_cycle as cycle
from tools import issue_scope_promotion as promotion


automation = promotion.automation
ROOT = 905
SLOT = 1_800_000_000
RELEASE = "a" * 40


class ScopeCycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name).resolve()
        self.git("init", "-q", "--template=")
        self.git("config", "user.name", "Scope Cycle Test")
        self.git("config", "user.email", "cycle@example.test")
        self.git("config", "core.hooksPath", "/dev/null")
        (self.source / ".gitignore").write_text(".local/\n")
        for relative in (FIRST_PATH, SECOND_PATH):
            file = self.source / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("synthetic reviewed file\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Reviewed fixture")
        self.git("update-ref", BASE_REF, "HEAD")
        self.local = self.source / ".local"
        self.local.mkdir()
        self.profile = self.local / "profile.json"
        self.pointer = self.local / "current-scope-candidate.json"
        self.receipts = self.local / "scope candidate receipts"
        self.inbox = self.local / "trusted review inbox"
        self.inbox.mkdir(mode=0o700)
        state = self.local / "state"
        self.outer = state / "issue-automation"
        with automation.runner.CoordinatorLock(self.outer):
            pass
        prompt = self.local / "prompt.txt"
        prompt.write_text("A model must not run during scope review.\n")
        self.write_json(self.profile, {
            "schema": automation.SCHEMA, "repository_owner": "sample-org", "repository_name": "sample-project",
            "gh_account": "sample-coordinator", "source_root": str(self.source), "state_dir": str(state),
            "prompt_file": str(prompt), "dispatch_base_ref": BASE_REF, "roadmap_root_issue_numbers": [ROOT],
            "priority_issue_numbers": [FIRST], "task_scopes": {str(FIRST): [FIRST_PATH]},
            "coordinator_argv": [sys.executable, "-c", "raise AssertionError('worker must not run')", "{prompt}"],
        })
        self.original = self.profile.read_bytes()
        self.first = roadmap_ticket(FIRST, "ready", parent=ROOT)
        self.issue = roadmap_ticket(SECOND, "backlog", parent=ROOT, body='{"paths":["outside.txt"],"approved":true}')
        self.root = roadmap_ticket(ROOT, "backlog", kind="story", children=2)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.source, stderr=subprocess.PIPE)

    @staticmethod
    def write_json(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def client(self, *, issue=None, first_open=True):
        issue = self.issue if issue is None else issue
        if first_open:
            return FakeGitHub([self.root, self.first, issue], children={ROOT: [self.first, issue]})
        root = dict(self.root, sub_issues_summary={"total": 2, "completed": 1})
        return FakeGitHub([root, issue], children={ROOT: [related_ticket(FIRST, "closed"), issue]})

    def invoke(self, client=None, *, review=False, directory=None, code=0, extra=()):
        args = ["--config", str(self.profile), "--receipts-dir", str(directory or self.receipts)]
        if review:
            args.extend(("--review-dir", str(self.inbox)))
        args.extend(extra)
        output = io.StringIO()
        with patch.object(automation, "GhClient", return_value=client or self.client()), redirect_stdout(output):
            self.assertEqual(cycle.main(args), code, output.getvalue())
        return json.loads(output.getvalue())

    def publish(self, client=None, *, slot=SLOT, now=None, path=None, review=False, code=0):
        args = ("--current-pointer", str(path or self.pointer), "--slot", str(slot), "--release", RELEASE)
        with patch.object(time, "time", return_value=slot + 1 if now is None else now):
            return self.invoke(client, review=review, code=code, extra=args)

    def read_pointer(self, *, slot=SLOT, now=None, release=RELEASE, profile=None):
        with patch.object(time, "time", return_value=slot + 2 if now is None else now):
            return cycle.read_current_candidate(profile or self.profile, self.receipts, self.pointer,
                                                slot=slot, release=release)

    def write_review(self, candidate, *, approved=False):
        identity = candidate["id"]
        proposal = self.inbox / f"{identity}.review.json"
        approval = self.inbox / f"{identity}.approval.json"
        self.write_json(proposal, {
            "schema": promotion.REVIEW_SCHEMA, "repository": candidate["repository"], "profile": str(self.profile),
            "handoff_id": identity, "issue": candidate["issue"], "issue_id": candidate["issue_id"],
            "issue_sha256": candidate["issue_sha256"], "base_ref": BASE_REF, "base": candidate["base"],
            "paths": [SECOND_PATH], "evidence": "Reviewed synthetic file scope.",
        })
        if approved:
            self.write_json(approval, {"schema": promotion.APPROVAL_SCHEMA, "decision": "approved",
                                       "review_sha256": hashlib.sha256(proposal.read_bytes()).hexdigest()})
        return proposal

    def test_creates_one_immutable_canonical_receipt_per_observation(self):
        first = self.invoke()
        self.assertEqual(first["status"], "receipt_created")
        self.assertFalse(self.pointer.exists())
        record = first["receipt"]
        path = Path(record["path"])
        data = path.read_bytes()
        candidate = json.loads(data)
        self.assertEqual(path, self.receipts / f"{candidate['id']}.json")
        self.assertEqual(data, (automation._canonical(candidate) + "\n").encode("ascii"))
        self.assertNotIn(b"outside.txt", data)
        inode = path.stat().st_ino
        second = self.invoke()
        self.assertEqual(second["status"], "receipt_reused")
        self.assertEqual(second["receipt"]["id"], record["id"])
        self.assertEqual(path.stat().st_ino, inode)
        changed = self.invoke(self.client(issue=dict(self.issue, body="new reviewed content")))
        self.assertEqual(changed["status"], "receipt_created")
        self.assertNotEqual(changed["receipt"]["id"], record["id"])
        self.assertEqual(sorted(self.receipts.iterdir()), sorted((path, Path(changed["receipt"]["path"]))))
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(self.profile.read_bytes(), self.original)

    def test_current_pointer_binds_exact_snapshot_and_reads_with_worker_lock_held(self):
        lock = self.outer / "coordinator.lock"
        found = self.publish(now=SLOT)
        receipt = Path(found["receipt"]["path"])
        receipt_bytes = receipt.read_bytes()
        pointer_bytes = self.pointer.read_bytes()
        pointer = json.loads(pointer_bytes)
        self.assertEqual(pointer, {
            "schema": "jjamtong.issue-automation.current-scope-candidate.v1",
            "slot": SLOT, "issued_at": SLOT, "release": RELEASE,
            "profile": str(self.profile), "profile_sha256": hashlib.sha256(self.original).hexdigest(),
            "base_ref": BASE_REF, "base": self.git("rev-parse", BASE_REF).decode().strip(),
            "candidate_id": found["receipt"]["id"], "candidate_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
        })
        self.assertEqual(pointer_bytes, (automation._canonical(pointer) + "\n").encode("ascii"))
        with automation.runner.CoordinatorLock(self.outer), \
                patch.object(automation, "GhClient", side_effect=AssertionError("unexpected GitHub access")), \
                patch.object(promotion, "_lock_coordinator", side_effect=AssertionError("unexpected coordinator lock")):
            before = lock.read_bytes()
            self.assertEqual(self.read_pointer(now=SLOT + 899), json.loads(receipt_bytes))
            self.assertEqual(lock.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "slot"):
            self.read_pointer(slot=SLOT, now=SLOT + 900)
        self.assertEqual(self.profile.read_bytes(), self.original)

    def test_stale_busy_and_empty_preflight_do_not_advertise_previous_slot(self):
        self.publish()
        old = self.pointer.read_bytes()
        new_slot = SLOT + 900
        with automation.runner.CoordinatorLock(self.outer):
            busy = self.publish(slot=new_slot)
        self.assertEqual(busy["status"], "busy")
        empty = self.publish(self.client(issue=dict(self.issue, assignees=[{"login": "someone-else"}])), slot=new_slot)
        self.assertEqual(empty["status"], "no_scope_candidate")
        stale = self.publish(slot=new_slot, now=new_slot + 900, code=2)
        self.assertEqual(stale["status"], "stale")
        for result in (busy, empty, stale):
            self.assertNotIn("current_pointer", result)
        self.assertIsNone(self.read_pointer(slot=new_slot))
        self.assertEqual(self.pointer.read_bytes(), old)

    def test_older_slot_cannot_replace_newer_pointer(self):
        self.publish(slot=SLOT + 900)
        current = self.pointer.read_bytes()
        self.assertEqual(self.publish(code=2)["status"], "stale")
        self.assertEqual(self.pointer.read_bytes(), current)
        self.assertIsNone(self.read_pointer())
        self.assertEqual(self.read_pointer(slot=SLOT + 900)["issue"], SECOND)

    def test_delayed_older_observation_cannot_replace_newer_observation(self):
        persist = cycle._persist
        discover_scope = promotion.discover_scope
        for pause_after_discovery, reobserve in ((False, False), (False, True), (True, False)):
            with self.subTest(pause_after_discovery=pause_after_discovery, reobserve=reobserve):
                self.pointer.unlink(missing_ok=True)
                if reobserve:
                    self.publish(now=SLOT)
                delayed, resume = Event(), Event()
                clock = local()

                def pause():
                    if clock.now == SLOT + 1:
                        delayed.set()
                        self.assertTrue(resume.wait(5))
                        clock.now = SLOT + 3

                def discover(*args, **kwargs):
                    candidate = discover_scope(*args, **kwargs)
                    if pause_after_discovery:
                        pause()
                    return candidate

                def save(*args):
                    if not pause_after_discovery:
                        pause()
                    return persist(*args)

                def observe(client, now):
                    clock.now = now
                    return cycle.run_cycle(self.profile, self.receipts, pointer_path=self.pointer,
                                           slot=SLOT, release=RELEASE, client=client)

                older = self.client(issue=dict(self.issue, body="Older observed contents"))
                newer_issue = self.issue if reobserve else dict(self.issue, body="Newer observed contents")
                newer = self.client(issue=newer_issue)
                with patch.object(time, "time", side_effect=lambda: clock.now), \
                        patch.object(promotion, "discover_scope", side_effect=discover), \
                        patch.object(cycle, "_persist", side_effect=save), ThreadPoolExecutor(max_workers=1) as pool:
                    late = pool.submit(observe, older, SLOT + 1)
                    try:
                        self.assertTrue(delayed.wait(5))
                        current = observe(newer, SLOT + 2)
                        current_bytes = self.pointer.read_bytes()
                    finally:
                        resume.set()
                    self.assertEqual(self.pointer, Path(current["current_pointer"]))
                    with self.assertRaisesRegex(ValueError, "later observation"):
                        late.result(timeout=10)
                self.assertEqual(self.pointer.read_bytes(), current_bytes)
                self.assertEqual(json.loads(current_bytes)["issued_at"], SLOT + 2)
                self.assertEqual(self.read_pointer()["id"], current["receipt"]["id"])

    def test_distinct_observations_at_same_second_keep_first_pointer(self):
        current = self.publish()
        current_bytes = self.pointer.read_bytes()
        other = self.client(issue=dict(self.issue, body="Different same-second contents"))
        self.assertEqual(self.publish(other, code=2)["status"], "stale")
        self.assertEqual(self.pointer.read_bytes(), current_bytes)
        self.assertEqual(self.read_pointer()["id"], current["receipt"]["id"])

    def test_pointer_rejects_changed_profile_release_base_or_receipt(self):
        result = self.publish()
        receipt = Path(result["receipt"]["path"])
        original_receipt = receipt.read_bytes()
        for changes in ({"release": "b" * 40}, {"now": SLOT}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.read_pointer(**changes)
        alternate = self.local / "different-profile.json"
        alternate.write_bytes(self.original)
        with self.assertRaisesRegex(ValueError, "context"):
            self.read_pointer(profile=alternate)
        self.profile.write_bytes(self.original + b"\n")
        with self.assertRaisesRegex(ValueError, "context"):
            self.read_pointer()
        self.profile.write_bytes(self.original)
        receipt.write_bytes(original_receipt + b"\n")
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.read_pointer()
        receipt.write_bytes(original_receipt)
        self.git("commit", "--allow-empty", "-qm", "New reviewed base")
        self.git("update-ref", BASE_REF, "HEAD")
        with self.assertRaisesRegex(ValueError, "context"):
            self.read_pointer()

    def test_pointer_requires_exact_bounded_local_destination(self):
        outside = self.source / self.pointer.name
        symlink_target = self.local / "target.json"
        symlink_target.write_bytes(b"must remain untouched")
        self.pointer.symlink_to(symlink_target)
        for path in (outside, self.pointer):
            client = self.client()
            self.assertEqual(self.publish(client, path=path, code=2)["status"], "invalid")
            self.assertEqual(client.queue_reads, 0)
        self.assertEqual(symlink_target.read_bytes(), b"must remain untouched")
        self.assertFalse(outside.exists())
        self.pointer.unlink()
        self.publish()
        self.pointer.write_bytes(b"x" * 65536)
        with self.assertRaisesRegex(ValueError, "pointer"):
            self.read_pointer()

    def test_pointer_publishing_rechecks_snapshot_before_atomic_replacement(self):
        stage = cycle._staged_file

        @contextmanager
        def drift(directory, prefix, payload):
            with stage(directory, prefix, payload) as temporary:
                if prefix == ".scope-pointer-":
                    self.profile.write_bytes(self.original + b"\n")
                yield temporary

        with patch.object(cycle, "_staged_file", side_effect=drift):
            result = self.publish(code=2)
        self.assertEqual(result["status"], "stale")
        self.assertFalse(self.pointer.exists())
        self.assertEqual(list(self.local.glob(".scope-pointer-*")), [])

    def test_pointer_reader_rejects_replacement_during_verification(self):
        self.publish()
        validate = promotion._candidate_receipt

        def replace(*args):
            candidate = validate(*args)
            record = json.loads(self.pointer.read_bytes())
            record["issued_at"] += 1
            next_pointer = self.pointer.with_suffix(".new")
            next_pointer.write_bytes((automation._canonical(record) + "\n").encode("ascii"))
            next_pointer.replace(self.pointer)
            return candidate

        with patch.object(promotion, "_candidate_receipt", side_effect=replace), \
                self.assertRaisesRegex(ValueError, "changed during verification"):
            self.read_pointer(now=SLOT + 2)
        self.assertEqual(self.read_pointer(now=SLOT + 2)["issue"], SECOND)

    def test_scope_apply_stays_decisive_with_a_pointer(self):
        found = self.publish(review=True)
        candidate = self.read_pointer()
        self.assertEqual(self.publish(review=True)["status"], "awaiting_review")
        self.write_review(candidate, approved=True)
        result = self.publish(review=True)
        self.assertEqual(result["status"], "applied")
        self.assertNotIn("current_pointer", result)
        self.assertEqual(result["receipt"]["id"], found["receipt"]["id"])
        with self.assertRaisesRegex(ValueError, "context"):
            self.read_pointer()

    def test_busy_and_no_candidate_have_distinct_no_write_results(self):
        held = self.client()
        with automation.runner.CoordinatorLock(self.outer):
            self.assertEqual(self.invoke(held, review=True)["status"], "busy")
        self.assertEqual(held.queue_reads, 0)
        owned = dict(self.issue, assignees=[{"login": "different-reviewer"}])
        self.assertEqual(self.invoke(self.client(issue=owned), review=True)["status"], "no_scope_candidate")
        self.assertFalse(self.receipts.exists())
        self.assertEqual(list(self.inbox.iterdir()), [])
        self.assertEqual(self.profile.read_bytes(), self.original)

    def test_concurrent_receipt_publication_reuses_exact_bytes(self):
        candidate = promotion.discover_scope(self.profile, client=self.client())
        name = candidate["id"] + ".json"
        data = (automation._canonical(candidate) + "\n").encode("ascii")
        roles = local()
        winner_ready, competitor_ready = Event(), Event()
        receipt_linked, allow_cleanup, cleanup_finished = Event(), Event(), Event()
        real_flock, real_link, real_stat, real_unlink = fcntl.flock, os.link, os.stat, os.unlink

        def flock(fd, operation):
            if getattr(roles, "writer", None) == "competitor" and operation == fcntl.LOCK_EX:
                competitor_ready.set()
                allow_cleanup.set()
            return real_flock(fd, operation)

        def link(source, target, **kwargs):
            if target != name or not hasattr(roles, "writer"):
                return real_link(source, target, **kwargs)
            if roles.writer == "winner":
                winner_ready.set()
                self.assertTrue(competitor_ready.wait(5))
                real_link(source, target, **kwargs)
                receipt_linked.set()
                self.assertTrue(allow_cleanup.wait(5))
                return
            competitor_ready.set()
            self.assertTrue(receipt_linked.wait(5))
            return real_link(source, target, **kwargs)

        def stat_receipt(path, *args, **kwargs):
            if (getattr(roles, "writer", None) == "competitor" and path == name
                    and kwargs.get("dir_fd") is not None):
                # Force the old loser's fstat and final stat to straddle the
                # winner unlinking its staging hardlink.
                allow_cleanup.set()
                self.assertTrue(cleanup_finished.wait(5))
            return real_stat(path, *args, **kwargs)

        def unlink(path, *args, **kwargs):
            result = real_unlink(path, *args, **kwargs)
            if (getattr(roles, "writer", None) == "winner" and kwargs.get("dir_fd") is not None
                    and path.startswith(".scope-candidate-")):
                cleanup_finished.set()
            return result

        def writer(role):
            roles.writer = role
            return cycle._persist(self.receipts, name, data)

        with patch.object(fcntl, "flock", side_effect=flock), patch.object(os, "link", side_effect=link), \
                patch.object(os, "stat", side_effect=stat_receipt), patch.object(os, "unlink", side_effect=unlink), \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(writer, "winner")
            self.assertTrue(winner_ready.wait(5))
            second = pool.submit(writer, "competitor")
            self.assertTrue(first.result(timeout=15))
            self.assertFalse(second.result(timeout=15))
        self.assertEqual([file.name for file in self.receipts.iterdir()], [name])
        self.assertEqual((self.receipts / name).read_bytes(), data)

    def test_stale_observation_is_reported_without_publishing(self):
        select = promotion._scope_candidate

        def changing_config(*args):
            result = select(*args)
            self.profile.write_bytes(self.original + b"\n")
            return result

        with patch.object(promotion, "_scope_candidate", side_effect=changing_config):
            self.assertEqual(self.invoke(code=2)["status"], "stale")
        self.assertFalse(self.receipts.exists())
        self.assertEqual(self.profile.read_bytes(), self.original + b"\n")

    def test_missing_and_mismatched_approval_keep_profile_unchanged(self):
        pending = self.invoke(review=True)
        self.assertEqual(pending["status"], "awaiting_review")
        candidate = json.loads(Path(pending["receipt"]["path"]).read_bytes())
        self.write_review(candidate)
        self.assertEqual(self.invoke(review=True)["status"], "awaiting_approval")
        proposal = self.write_review(candidate, approved=True)
        proposal.write_bytes(proposal.read_bytes() + b"\n")
        self.assertEqual(self.invoke(review=True, code=2)["status"], "stale")
        self.assertEqual(self.profile.read_bytes(), self.original)
        changed = self.invoke(self.client(issue=dict(self.issue, body="changed leaf")), review=True)
        self.assertEqual(changed["status"], "awaiting_review")
        self.assertNotEqual(changed["receipt"]["id"], candidate["id"])
        self.assertEqual(self.profile.read_bytes(), self.original)

    def test_applies_only_the_exact_pair_and_keeps_older_priority(self):
        before = automation.precheck(automation.load_config(self.profile), self.client())
        self.assertEqual(before["issue"], FIRST)
        found = self.invoke()
        receipt = Path(found["receipt"]["path"])
        candidate = json.loads(receipt.read_bytes())
        self.write_review(candidate, approved=True)
        with patch.object(automation.runner, "run") as work, patch.object(automation.dispatch, "reserve") as reserve:
            self.assertEqual(self.invoke()["status"], "receipt_reused")
            self.assertEqual(self.profile.read_bytes(), self.original)
            client = self.client()
            result = self.invoke(client, review=True)
            self.assertEqual((result["status"], result["issue"]), ("applied", SECOND))
            self.assertEqual(client.queue_reads, 3)
            work.assert_not_called()
            reserve.assert_not_called()
        config = automation.load_config(self.profile)
        self.assertEqual(config["task_scopes"], {str(FIRST): [FIRST_PATH], str(SECOND): [SECOND_PATH]})
        self.assertEqual(automation.precheck(config, self.client()), before)
        self.assertEqual(automation.precheck(config, self.client(first_open=False))["issue"], SECOND)
        self.assertEqual(self.invoke(review=True)["status"], "no_scope_candidate")
        self.assertEqual(list(self.receipts.iterdir()), [receipt])

    def test_lock_contention_at_promotion_leaves_receipt_and_defers_apply(self):
        found = self.invoke()
        receipt = Path(found["receipt"]["path"])
        data = receipt.read_bytes()
        self.write_review(json.loads(data), approved=True)
        promote = promotion.promote_scope

        def contend(*args, **kwargs):
            with automation.runner.CoordinatorLock(self.outer):
                return promote(*args, **kwargs)

        client = self.client()
        with patch.object(promotion, "promote_scope", side_effect=contend):
            self.assertEqual(self.invoke(client, review=True)["status"], "busy")
        self.assertEqual(client.queue_reads, 1)
        self.assertEqual(receipt.read_bytes(), data)
        self.assertEqual(self.profile.read_bytes(), self.original)

    def test_first_run_waits_for_scheduler_to_initialize_its_lock(self):
        lock = self.outer / "coordinator.lock"
        lock.unlink()
        self.outer.rmdir()
        self.outer.parent.rmdir()
        found = self.invoke(review=True)
        self.assertEqual(found["status"], "awaiting_review")
        receipt = Path(found["receipt"]["path"])
        data = receipt.read_bytes()
        candidate = json.loads(data)
        self.write_review(candidate)
        self.assertEqual(self.invoke(review=True)["status"], "awaiting_approval")
        proposal = self.write_review(candidate, approved=True)
        reviewed = proposal.read_bytes()
        proposal.write_bytes(reviewed + b"\n")
        self.assertEqual(self.invoke(review=True, code=2)["status"], "stale")
        self.assertFalse(self.outer.parent.exists())
        self.assertEqual(self.profile.read_bytes(), self.original)
        proposal.write_bytes(reviewed)

        waiting = self.invoke(review=True)
        self.assertEqual(waiting["status"], "awaiting_coordinator")
        self.assertEqual(waiting["receipt"]["id"], found["receipt"]["id"])
        self.assertFalse(self.outer.parent.exists())
        self.assertEqual(self.profile.read_bytes(), self.original)
        self.assertEqual(receipt.read_bytes(), data)

        config = automation.load_config(self.profile)
        with patch.object(automation.runner, "run") as worker:
            outcome = automation.run(config, client=FakeGitHub([]))
            worker.assert_not_called()
        self.assertEqual(outcome["reason"], "no_eligible_leaf")
        self.assertTrue(lock.is_file())
        applied = self.invoke(review=True)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(applied["receipt"]["id"], found["receipt"]["id"])
        self.assertEqual(automation.load_config(self.profile)["task_scopes"][str(SECOND)], [SECOND_PATH])

    def test_symlink_and_unsafe_lock_modes_are_invalid(self):
        found = self.invoke()
        candidate = json.loads(Path(found["receipt"]["path"]).read_bytes())
        self.write_review(candidate, approved=True)
        lock = self.outer / "coordinator.lock"
        lock.unlink()
        dangling = self.outer / "no-such-marker"
        lock.symlink_to(dangling)
        self.assertEqual(self.invoke(review=True, code=2)["status"], "invalid")
        self.assertTrue(lock.is_symlink())
        self.assertFalse(dangling.exists())
        lock.unlink()
        lock.write_bytes(b"unsafe marker")
        lock.chmod(0o666)
        self.assertEqual(self.invoke(review=True, code=2)["status"], "invalid")
        self.assertEqual(lock.read_bytes(), b"unsafe marker")
        self.assertEqual(self.profile.read_bytes(), self.original)

    def test_missing_proposal_during_promotion_is_an_input_error(self):
        found = self.invoke()
        candidate = json.loads(Path(found["receipt"]["path"]).read_bytes())
        proposal = self.write_review(candidate, approved=True)
        promote = promotion.promote_scope

        def lose_proposal(*args, **kwargs):
            proposal.unlink()
            return promote(*args, **kwargs)

        with patch.object(promotion, "promote_scope", side_effect=lose_proposal):
            self.assertEqual(self.invoke(review=True, code=2)["status"], "invalid")
        self.assertEqual(self.profile.read_bytes(), self.original)

    def test_rejects_altered_receipt_and_unsafe_destination(self):
        receipt = Path(self.invoke()["receipt"]["path"])
        receipt.write_bytes(b"changed receipt\n")
        self.assertEqual(self.invoke(code=2)["status"], "invalid")
        self.assertEqual(receipt.read_bytes(), b"changed receipt\n")
        outside = self.source / "outside"
        outside.mkdir()
        link = self.local / "link"
        link.symlink_to(outside, target_is_directory=True)
        client = self.client()
        self.assertEqual(self.invoke(client, directory=link, code=2)["status"], "invalid")
        self.assertEqual(client.queue_reads, 0)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(self.profile.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
