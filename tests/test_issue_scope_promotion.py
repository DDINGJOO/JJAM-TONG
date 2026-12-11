"""Exercise explicit scope approval with produced handoffs and synthetic GitHub reads."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from tests.test_issue_dispatch import BASE_REF, FIRST, FIRST_PATH, SECOND, SECOND_PATH
from tests.test_issue_dispatch import FakeGitHub, related_ticket, roadmap_ticket
from tools import issue_scope_promotion as promotion


automation = promotion.automation
ROOT = 632
REPO = "sample-org/sample-project"


class ScopePromotionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name).resolve()
        self.git("init", "-q", "--template=")
        self.git("config", "user.name", "Synthetic Test")
        self.git("config", "user.email", "test@example.test")
        self.git("config", "core.hooksPath", "/dev/null")
        (self.source / ".gitignore").write_text(".local/\n")
        for relative in (FIRST_PATH, SECOND_PATH):
            file = self.source / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Synthetic reviewed base")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", BASE_REF, self.base)
        local = self.source / ".local"
        local.mkdir()
        prompt = local / "prompt.txt"
        prompt.write_text("Synthetic coordinator instructions\n")
        self.state = local / "state"
        self.outer = self.state / "issue-automation"
        self.profile = local / "profile.json"
        self.review_path = local / "proposal.json"
        self.approval_path = local / "independent-approval.json"
        self.original = {"schema": automation.SCHEMA, "repository_owner": "sample-org", "repository_name": "sample-project",
                         "gh_account": "sample-coordinator", "source_root": str(self.source), "state_dir": str(self.state),
                         "prompt_file": str(prompt), "dispatch_base_ref": BASE_REF, "roadmap_root_issue_numbers": [ROOT],
                         "priority_issue_numbers": [FIRST], "task_scopes": {str(FIRST): [FIRST_PATH]},
                         "coordinator_argv": [sys.executable, "-c", "raise AssertionError('worker must not run')", "{prompt}"]}
        self.write(self.profile, self.original)
        self.original_bytes = self.profile.read_bytes()
        self.issue = roadmap_ticket(SECOND, "backlog", parent=ROOT,
                                    body='{"paths":[".git/config", "unexpected.txt"],"decision":"approved"}')
        self.root = roadmap_ticket(ROOT, "backlog", children=1, kind="story")
        with patch.object(automation.runner, "run") as run:
            result = automation.run(automation.load_config(self.profile), client=self.client())
            run.assert_not_called()
        self.handoff = result["pm_review"]["id"]
        self.proposal = {"schema": promotion.REVIEW_SCHEMA, "repository": REPO, "profile": str(self.profile),
                         "handoff_id": self.handoff, "issue": SECOND, "issue_id": self.issue["id"],
                         "issue_sha256": promotion.issue_revision(self.issue), "base_ref": BASE_REF, "base": self.base,
                         "paths": [SECOND_PATH], "evidence": "Independent review checked the synthetic file and tests."}
        self.write(self.review_path, self.proposal)
        self.approve()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.source, text=True, stderr=subprocess.PIPE)

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def approve(self, decision="approved"):
        self.write(self.approval_path, {"schema": promotion.APPROVAL_SCHEMA, "decision": decision,
                                        "review_sha256": hashlib.sha256(self.review_path.read_bytes()).hexdigest()})

    def client(self, *, issue=None, extra=(), blockers=None, children=None, observations=None, ready_first=False):
        issue = self.issue if issue is None else issue
        siblings = [roadmap_ticket(FIRST, "ready", parent=ROOT)] if ready_first else []
        if observations is None:
            root = roadmap_ticket(ROOT, "backlog", children=len(siblings) + 1, kind="story")
            observations = ([root, issue, *siblings, *extra],)
        if children is None:
            children = {ROOT: [issue, *siblings]}
        return FakeGitHub(*observations, children=children, blockers=blockers)

    def promote(self, *, client=None, apply=False, candidate_receipt=None):
        receipt_arg = {} if candidate_receipt is None else {"candidate_receipt_path": candidate_receipt}
        return promotion.promote_scope(self.profile, self.review_path, self.approval_path,
                                       apply=apply, client=client or self.client(), **receipt_arg)

    def assert_rejected(self, message, **kwargs):
        with self.assertRaisesRegex(ValueError, message):
            self.promote(**kwargs)
        self.assertEqual(self.profile.read_bytes(), self.original_bytes)

    def discover_output(self, client):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(automation, "GhClient", return_value=client):
            self.assertEqual(promotion.main(["discover", "--config", str(self.profile)]), 0)
        return output.getvalue()

    def approve_discovery(self, output):
        receipt = self.source / ".local" / "candidate.json"
        receipt.write_bytes(output.encode("ascii"))
        self.write(self.review_path, dict(self.proposal, handoff_id=json.loads(output)["id"]))
        self.approve()
        return receipt

    def test_discover_approve_and_dispatch_in_existing_order(self):
        config = automation.load_config(self.profile)
        before_selection = automation.precheck(config, self.client(ready_first=True))
        self.assertEqual(before_selection["issue"], FIRST)
        before = {p: p.read_bytes() for p in self.outer.rglob("*") if p.is_file()}
        with patch.object(automation.runner, "run") as run, patch.object(automation.dispatch, "reserve") as reserve:
            output = self.discover_output(self.client(ready_first=True))
            record = json.loads(output)
            self.assertEqual((record["status"], record["issue"], record["issue_id"]),
                             ("needs_trusted_scope", SECOND, self.issue["id"]))
            self.assertNotEqual(record["id"], self.handoff)
            self.assertNotIn("unexpected.txt", output)
            self.assertEqual(self.discover_output(self.client()), output)
            self.assertEqual(self.profile.read_bytes(), self.original_bytes)
            self.assertEqual({p: p.read_bytes() for p in self.outer.rglob("*") if p.is_file()}, before)
            receipt = self.approve_discovery(output)
            ready = roadmap_ticket(SECOND, "ready", parent=ROOT, body=self.issue["body"])
            preview = self.promote(client=self.client(issue=ready, ready_first=True), candidate_receipt=receipt)
            self.assertEqual(preview["status"], "preview")
            applied = self.promote(client=self.client(ready_first=True), apply=True, candidate_receipt=receipt)
            self.assertEqual((applied["status"], applied["handoff_id"]), ("applied", record["id"]))
            run.assert_not_called()
            reserve.assert_not_called()
        config = automation.load_config(self.profile)
        self.assertEqual(automation.precheck(config, self.client(ready_first=True)), before_selection)
        closed_first = related_ticket(FIRST, "closed")
        root = dict(self.root, sub_issues_summary={"total": 2, "completed": 1})
        after = self.client(observations=([root, self.issue],), children={ROOT: [closed_first, self.issue]})
        self.assertEqual(automation.precheck(config, after)["issue"], SECOND)

    def test_candidate_receipt_rejects_reparented_leaf_and_changed_closed_prerequisites(self):
        prior = {SECOND: [related_ticket(571, "closed")]}
        output = self.discover_output(self.client(ready_first=True, blockers=prior))
        receipt = self.approve_discovery(output)
        changed = {SECOND: [related_ticket(572, "closed")]}
        self.assert_rejected("scope candidate prerequisites changed",
                             client=self.client(ready_first=True, blockers=changed),
                             apply=True, candidate_receipt=receipt)
        branch = roadmap_ticket(886, "in-progress", parent=ROOT, children=1, kind="story")
        reparented = dict(self.issue, parent_issue_url=branch["repository_url"] + "/issues/886")
        first = roadmap_ticket(FIRST, "ready", parent=ROOT)
        root = roadmap_ticket(ROOT, "backlog", children=2, kind="story")
        moved = self.client(observations=([root, first, branch, reparented],), blockers=prior,
                            children={ROOT: [first, branch], 886: [reparented]})
        self.assert_rejected("scope candidate ancestry changed", client=moved, apply=True, candidate_receipt=receipt)
        receipt.write_bytes(output.encode("ascii") + b" ")
        self.assert_rejected("invalid scope candidate receipt", apply=True, candidate_receipt=receipt)

    def test_discovery_rejects_duplicate_scope_declarations_before_reading_github(self):
        duplicate = json.dumps({"task_scopes": {str(SECOND): [SECOND_PATH]}}).encode()
        self.profile.write_bytes(duplicate[:-1] + b"," + self.original_bytes.lstrip()[1:])
        client = self.client(ready_first=True)
        with self.assertRaisesRegex(ValueError, "duplicate local scope promotion fields"):
            promotion.discover_scope(self.profile, client=client)
        self.assertEqual(client.queue_reads, 0)

    def test_discovery_validates_unscoped_issue_before_emitting_a_receipt(self):
        owned = dict(self.issue, assignees=[{"login": "other-reviewer"}])
        title_only = dict(self.issue, labels=[{"name": "status:backlog"}], title="[TASK] Synthetic")
        nonleaf = roadmap_ticket(SECOND, "backlog", parent=ROOT, children=1)
        child = roadmap_ticket(871, "in-progress", parent=SECOND)
        first = roadmap_ticket(FIRST, "ready", parent=ROOT)
        cases = (
            self.client(issue=owned, ready_first=True),
            self.client(issue=title_only, ready_first=True),
            self.client(ready_first=True, blockers={SECOND: [related_ticket(571, "open")]}),
            self.client(issue=nonleaf, extra=[child], ready_first=True,
                        children={ROOT: [first, nonleaf], SECOND: [child]}),
        )
        for client in cases:
            with self.subTest(client=client):
                result = json.loads(self.discover_output(client))
                self.assertEqual(result["status"], "no_scope_candidate")
                self.assertNotIn("id", result)
        mismatched = self.client(ready_first=True, children={ROOT: [first, dict(self.issue, id=1)]})
        with self.assertRaisesRegex(ValueError, "roadmap ancestry does not match"):
            promotion.discover_scope(self.profile, client=mismatched)
        with patch.object(automation, "MAX_ROADMAP_PAGES", 2):
            with self.assertRaisesRegex(ValueError, "verification exceeded GitHub page limit"):
                promotion.discover_scope(self.profile, client=self.client(ready_first=True))

    def test_discovery_uses_trusted_root_and_explicit_priority_order(self):
        alternate_root, alternate_issue = 1998, 1999
        other_root = roadmap_ticket(alternate_root, "in-progress", children=1, kind="epic")
        other = roadmap_ticket(alternate_issue, "backlog", parent=alternate_root)
        queue = [self.root, self.issue, other, other_root]
        children = {ROOT: [self.issue], alternate_root: [other]}
        config = dict(self.original, roadmap_root_issue_numbers=[alternate_root, ROOT])
        self.write(self.profile, config)
        result = promotion.discover_scope(self.profile, client=FakeGitHub(queue, children=children))
        self.assertEqual(result["ancestry"][0][0], alternate_root)
        self.write(self.profile, dict(config, priority_issue_numbers=[SECOND, FIRST]))
        result = promotion.discover_scope(self.profile, client=FakeGitHub(queue, children=children))
        self.assertEqual(result["issue"], SECOND)

    def test_discovery_cannot_use_a_running_or_reserved_candidate_and_never_creates_a_lock(self):
        lock = self.outer / "coordinator.lock"
        with automation.runner.CoordinatorLock(self.outer):
            with self.assertRaisesRegex(ValueError, "coordinator is already running"):
                promotion.discover_scope(self.profile, client=self.client(ready_first=True))
        lock.unlink()
        self.assertEqual(promotion.discover_scope(self.profile, client=self.client(ready_first=True))["issue"], SECOND)
        self.assertFalse(lock.exists())
        saved = automation.dispatch.reserve(self.outer, SECOND, "a" * 64, self.base, "b" * 64,
                                            repository=REPO, issue_id=self.issue["id"], scopes=[SECOND_PATH])
        result = promotion.discover_scope(self.profile, client=self.client(ready_first=True))
        self.assertEqual(result["status"], "no_scope_candidate")
        self.assertEqual(automation.dispatch.reservations(self.outer), [saved])

    def test_preview_apply_and_retry_reuse_scheduler_without_running_a_worker(self):
        before = sorted(self.outer.rglob("*"))
        lock = self.outer / "coordinator.lock"
        before_lock = lock.read_bytes()
        client = self.client(ready_first=True)
        before_selection = automation.precheck(automation.load_config(self.profile), self.client(ready_first=True))
        self.assertEqual((before_selection["status"], before_selection["issue"]), ("ready", FIRST))
        with patch.object(automation.runner, "run") as run, patch.object(automation.dispatch, "reserve") as reserve:
            self.assertEqual(self.promote(client=self.client(ready_first=True))["status"], "preview")
            self.assertEqual(self.profile.read_bytes(), self.original_bytes)
            self.assertEqual(sorted(self.outer.rglob("*")), before)
            result = self.promote(client=client, apply=True)
            self.assertEqual((result["status"], result["paths"]), ("applied", [SECOND_PATH]))
            self.assertEqual(client.queue_reads, 2)
            run.assert_not_called()
            reserve.assert_not_called()
        expected = dict(self.original, task_scopes={str(FIRST): [FIRST_PATH], str(SECOND): [SECOND_PATH]})
        self.assertEqual(json.loads(self.profile.read_bytes()), expected)
        applied = self.profile.read_bytes()
        with patch.object(automation, "_write", side_effect=AssertionError("retry wrote a profile")):
            self.assertEqual(self.promote(client=self.client(ready_first=True), apply=True)["status"], "already_applied")
        self.assertEqual(self.profile.read_bytes(), applied)
        self.assertEqual(lock.read_bytes(), before_lock)
        self.assertEqual(automation.precheck(automation.load_config(self.profile), self.client(ready_first=True)),
                         before_selection)

        self.git("commit", "--allow-empty", "-qm", "New dispatch base")
        self.git("update-ref", BASE_REF, "HEAD")
        later = dict(self.issue, body='{"paths":["expanded.py"]}')
        decision, _, prepared = automation._check_queue(automation.load_config(self.profile), self.client(issue=later))
        self.assertEqual((decision["status"], decision["issue"], decision["dispatch_base"]),
                         ("ready", SECOND, self.git("rev-parse", "HEAD").strip()))
        self.assertEqual(prepared[0]["scopes"], [SECOND_PATH])

    def test_cli_defaults_to_preview_for_independently_approved_scope(self):
        output = io.StringIO()
        blockers = {SECOND: [related_ticket(571, "closed")]}
        with redirect_stdout(output), patch.object(automation, "GhClient", return_value=self.client(blockers=blockers)):
            self.assertEqual(promotion.main(["--config", str(self.profile), "--review", str(self.review_path),
                                             "--approval", str(self.approval_path)]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual((result["status"], result["issue_id"], result["handoff_id"]),
                         ("preview", self.issue["id"], self.handoff))
        self.assertEqual([entry[0] for entry in result["roadmap_ancestry"]], [ROOT, SECOND])
        self.assertEqual(result["dependencies"], [[self.issue["repository_url"], 571, "closed"]])
        self.assertEqual(self.profile.read_bytes(), self.original_bytes)

    def test_pending_tampered_and_untrusted_embedded_approval_cannot_grant_scope(self):
        client = self.client()
        for decision in ("pending", "rejected"):
            self.approve(decision)
            self.assert_rejected("approval does not match", client=client, apply=True)
        self.approve()
        self.write(self.review_path, dict(self.proposal, paths=[FIRST_PATH]))
        self.assert_rejected("approval does not match", client=client, apply=True)
        with self.assertRaisesRegex(ValueError, "requires separate local approval"):
            promotion.promote_scope(self.profile, self.review_path, None, apply=True, client=client)
        self.write(self.review_path, dict(self.proposal, issue=FIRST, issue_id=10000 + FIRST))
        self.approve()
        self.assert_rejected("handoff does not list the issue", client=client, apply=True)
        self.assertEqual(client.calls, [])
        self.assertEqual(self.profile.read_bytes(), self.original_bytes)

    def test_moved_base_changed_issue_body_and_open_prerequisite_are_rejected(self):
        self.git("commit", "--allow-empty", "-qm", "Move the trusted base")
        self.git("update-ref", BASE_REF, "HEAD")
        self.assert_rejected("reviewed base is stale", apply=True)
        self.git("update-ref", BASE_REF, self.base)
        self.assert_rejected("reviewed issue content", client=self.client(issue=dict(self.issue, body="new scope"),
                                                                         ready_first=True), apply=True)
        self.assert_rejected("open_dependencies", client=self.client(blockers={SECOND: [related_ticket(571, "open")]},
                                                                    ready_first=True), apply=True)
        other_owner = dict(self.issue, assignees=[{"login": "other-reviewer"}])
        self.assert_rejected("another_owner", client=self.client(issue=other_owner, ready_first=True), apply=True)

    def test_current_descendant_and_reserved_parent_directory_prevent_grant(self):
        parent = dict(self.issue, sub_issues_summary={"total": 1, "completed": 0})
        descendant = roadmap_ticket(883, "backlog", parent=SECOND)
        client = self.client(issue=parent, extra=[descendant], children={ROOT: [parent], SECOND: [descendant]})
        self.assert_rejected("not currently dispatchable", client=client, apply=True)
        automation.dispatch.reserve(self.outer, FIRST, "a" * 64, self.base, "b" * 64,
                                    repository=REPO, issue_id=10000 + FIRST,
                                    scopes=[str(Path(SECOND_PATH).parent)])
        self.assert_rejected("scope_owned_by_open_dispatch", client=self.client(ready_first=True), apply=True)

    def test_ready_candidate_still_needs_current_same_repository_roadmap(self):
        ready = dict(self.issue, labels=[{"name": "status:ready"}, {"name": "kind:task"}])
        self.assertEqual(self.promote(client=self.client(issue=ready))["status"], "preview")
        foreign = dict(ready, repository_url="https://api.github.com/repos/elsewhere/elsewhere")
        self.assert_rejected("no longer a leaf in its roadmap",
                             client=self.client(issue=foreign, ready_first=True), apply=True)
        self.assertEqual(self.promote(client=self.client(issue=ready, ready_first=True))["status"], "preview")
        non_task = roadmap_ticket(SECOND, "ready", parent=ROOT, kind="story", body=self.issue["body"])
        self.assert_rejected("task_kind_required", client=self.client(issue=non_task, ready_first=True), apply=True)
        mismatched = dict(ready, id=ready["id"] + 1)
        siblings = [roadmap_ticket(FIRST, "ready", parent=ROOT), mismatched]
        self.assert_rejected("roadmap ancestry does not match",
                             client=self.client(issue=ready, children={ROOT: siblings}, ready_first=True), apply=True)

    def test_closed_or_in_progress_candidate_stays_ineligible_behind_a_ready_issue(self):
        in_progress = roadmap_ticket(SECOND, "in-progress", parent=ROOT, body=self.issue["body"])
        for current in (dict(self.issue, state="closed"), in_progress):
            with self.subTest(state=current["state"], labels=current["labels"]):
                self.assert_rejected("not currently dispatchable",
                                     client=self.client(issue=current, ready_first=True), apply=True)

    def test_higher_priority_reservation_keeps_its_claim_during_scope_approval(self):
        config = automation.load_config(self.profile)
        decision, _, (task, identity, issue, _) = automation._check_queue(config, self.client(ready_first=True))
        self.assertEqual(decision["issue"], FIRST)
        saved = automation.dispatch.reserve(self.outer, FIRST, identity, self.base, automation.runner.identity(task),
                                            repository=REPO, issue_id=issue["id"], scopes=[FIRST_PATH])
        self.assertEqual(self.promote(client=self.client(ready_first=True), apply=True)["status"], "applied")
        self.assertEqual(automation.dispatch.reservations(self.outer), [saved])
        self.assertEqual(automation.precheck(automation.load_config(self.profile), self.client(ready_first=True)),
                         decision)

    def test_existing_reservation_cannot_transfer_control_to_the_new_approval(self):
        config = automation.load_config(self.profile)
        staged = dict(config, task_scopes={**config["task_scopes"], str(SECOND): [SECOND_PATH]})
        decision, _, (task, identity, _, _) = automation._check_queue(staged, self.client())
        self.assertEqual(decision["issue"], SECOND)
        automation.dispatch.reserve(self.outer, SECOND, identity, self.base, automation.runner.identity(task),
                                    repository=REPO, issue_id=self.issue["id"], scopes=[SECOND_PATH])
        self.assert_rejected("reviewed issue already has a dispatch reservation", apply=True)

    def test_confirmed_inputs_and_lock_are_required_for_apply(self):
        with automation.runner.CoordinatorLock(self.outer):
            self.assert_rejected("coordinator is already running")
            self.assert_rejected("coordinator is already running", apply=True)
        changed = dict(self.issue, body="changed during confirmation")
        client = self.client(observations=([self.root, self.issue], [self.root, changed]))
        self.assert_rejected("reviewed issue content", client=client, apply=True)
        self.assertEqual(client.queue_reads, 2)
        client = self.client()
        get_page = client.get_page

        def edit_profile(endpoint):
            if client.queue_reads == 1 and "state=open" in endpoint:
                self.write(self.profile, dict(self.original, priority_issue_numbers=[SECOND, FIRST]))
            return get_page(endpoint)

        client.get_page = edit_profile
        with self.assertRaisesRegex(ValueError, "inputs changed during confirmation"):
            self.promote(client=client, apply=True)
        self.assertEqual(json.loads(self.profile.read_bytes())["task_scopes"], self.original["task_scopes"])
        self.assertEqual(json.loads(self.profile.read_bytes())["priority_issue_numbers"], [SECOND, FIRST])

    def test_invalid_approval_and_lock_aliases_cannot_truncate_local_inputs(self):
        lock = self.outer / "coordinator.lock"
        lock.write_bytes(b"old lock marker")
        self.approve("pending")
        self.assert_rejected("approval does not match", apply=True)
        self.assertEqual(lock.read_bytes(), b"old lock marker")
        self.approve()
        self.assert_rejected("open_dependencies", client=self.client(blockers={SECOND: [related_ticket(571, "open")]}),
                             apply=True)
        self.assertEqual(lock.read_bytes(), b"old lock marker")
        lock.write_bytes(self.original_bytes)
        with self.assertRaisesRegex(ValueError, "invalid scope promotion lock path"):
            promotion.promote_scope(lock, self.review_path, self.approval_path, apply=True, client=self.client())
        self.assertEqual(lock.read_bytes(), self.original_bytes)
        lock.unlink()
        os.link(self.profile, lock)
        self.approve()
        self.assert_rejected("invalid scope promotion lock file", apply=True)
        self.assertEqual(lock.read_bytes(), self.original_bytes)

    def test_existing_different_scope_and_unsafe_approved_path_are_rejected(self):
        self.write(self.review_path, dict(self.proposal, paths=["../outside"]))
        self.approve()
        self.assert_rejected("invalid task scope", apply=True)
        self.write(self.review_path, dict(self.proposal, paths=[SECOND_PATH, FIRST_PATH]))
        self.approve()
        self.assert_rejected("normalized ordered path list", apply=True)
        self.write(self.review_path, self.proposal)
        self.approve()
        old_scopes = {**self.original["task_scopes"], str(SECOND): [FIRST_PATH]}
        self.write(self.profile, dict(self.original, task_scopes=old_scopes))
        with self.assertRaisesRegex(ValueError, "would replace an existing scope"):
            self.promote(apply=True)
        self.assertEqual(json.loads(self.profile.read_bytes())["task_scopes"], old_scopes)


if __name__ == "__main__":
    unittest.main()
