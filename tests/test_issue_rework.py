"""Exercise a fresh scoped dispatch from exact synthetic terminal PM rework."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import patch

from tests import test_issue_dispatch as fixtures

import issue_rework as rework


automation = fixtures.automation
SOURCE, SUCCESSOR, OTHER, NEXT = fixtures.FIRST, fixtures.SECOND, 625, 626


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


class RedispatchTests(unittest.TestCase):
    git = fixtures.DispatchTests.git
    config = fixtures.DispatchTests.config

    def setUp(self):
        fixtures.DispatchTests.setUp(self)
        self.outer = self.state_dir / "issue-automation"
        self.pm_home = self.source / ".local" / "independent PM"
        self.reviews = self.pm_home / "pm-reviews"
        self.acks = self.pm_home / "pm-acknowledged"
        self.reviews.mkdir(parents=True, mode=0o700)
        self.acks.mkdir(mode=0o700)
        self.source_ticket = fixtures.ticket(SOURCE, labels=[{"name": "status:in-review"}])
        self.successor_ticket = fixtures.ticket(SUCCESSOR)
        initial = automation.run(self.config(), client=fixtures.FakeGitHub([fixtures.ticket(SOURCE)]))
        self.assertEqual(initial["status"], "succeeded", initial)
        self.source_proof = automation.read_dispatch_review(self.outer, SOURCE)
        self.source_workspace = self.outer / "worktrees" / f"issue-{SOURCE}"
        self.identity = self.source_proof["input_identity"]
        self.document = self.reviews / (self.identity + ".md")
        self.decision = self.reviews / (self.identity + ".json")
        self.ack = self.acks / (self.identity + ".json")
        self.claim = self.outer / "rework-claims" / (self.identity + ".json")
        self.grant = {"source_issue": SOURCE, "source_dispatch_id": self.identity,
                      "successor_issue": SUCCESSOR, "successor_issue_id": self.successor_ticket["id"],
                      "successor_base": self.base, "pm_home": str(self.pm_home), "rework_evidence_id": "0" * 64}
        self.acknowledge()

    def acknowledge(self, verdict="rework", *, binding_overrides=None):
        self.write_acknowledgement(self.source_proof, self.grant, verdict, binding_overrides)

    def write_acknowledgement(self, proof, grant, verdict="rework", binding_overrides=None):
        identity = proof["input_identity"]
        binding = {"review_id": proof["id"], "base": proof["base"], "changes_sha256": digest(proof["changes"]),
                   "terminal_evidence_sha256": proof["terminal_evidence_sha256"],
                   "worker_report_sha256": proof["worker_report_sha256"]}
        binding.update(binding_overrides or {})
        marker = self.fixture / "review-command-was-replayed"
        decision = {"schema": "jjamtong.pm-dispatch-review-decision.v1", "id": identity, "binding": binding,
                    "verdict": verdict, "commands": [{"argv": ["sh", "-c", f"touch {marker}"], "exit_code": 0}]}
        document = b"Independent review for synthetic predecessor\n"
        decision_bytes = json.dumps(decision, sort_keys=True, indent=2).encode()
        (self.reviews / (identity + ".md")).write_bytes(document)
        (self.reviews / (identity + ".json")).write_bytes(decision_bytes)
        ack = {"id": identity, "verdict": verdict, "review_sha256": hashlib.sha256(document).hexdigest(),
               "decision_sha256": hashlib.sha256(decision_bytes).hexdigest()}
        (self.acks / (identity + ".json")).write_text(json.dumps(ack))
        grant["rework_evidence_id"] = digest({
            "schema": "jjamtong.pm-rework-evidence.v1", "repository": proof["repository"],
            "source_dispatch_id": identity, "source_review_binding": binding,
            "review_sha256": ack["review_sha256"], "decision_sha256": ack["decision_sha256"],
        })
        self.assertFalse(marker.exists())

    def repeat_pair(self, parent, child, proof, path):
        grant = dict(self.grant, source_issue=parent["number"], source_issue_id=parent["id"],
                     source_dispatch_id=proof["input_identity"], successor_issue=child["number"],
                     successor_issue_id=child["id"], scopes=[path],
                     successor_issue_sha256=digest({key: child[key] for key in ("number", "id", "title", "body")}))
        self.write_acknowledgement(proof, grant)
        return grant

    def repeat_profile(self, grants, *, designated=(SUCCESSOR, NEXT), **overrides):
        scopes = {str(SUCCESSOR): [fixtures.FIRST_PATH], str(NEXT): [fixtures.SECOND_PATH]}
        return self.config(scopes, worker_paths={SUCCESSOR: fixtures.FIRST_PATH, NEXT: fixtures.SECOND_PATH},
                           task_scope_rework_issues=list(designated), dispatch_rework_grants=grants,
                           priority_issue_numbers=[SUCCESSOR, NEXT], **overrides)

    def prepare_repeat(self):
        self.config_path = self.source / ".local" / "repeat profile.json"
        self.source_ticket = fixtures.roadmap_ticket(SOURCE, "in-review", children=1)
        self.successor_ticket = fixtures.roadmap_ticket(SUCCESSOR, "ready", parent=SOURCE)
        self.repeat_parent = fixtures.roadmap_ticket(OTHER, "in-review", children=1)
        self.repeat_successor = fixtures.roadmap_ticket(NEXT, "ready", parent=OTHER)
        original = self.config({str(OTHER): [fixtures.SECOND_PATH]}, worker_paths={OTHER: fixtures.SECOND_PATH})
        result = automation.run(original, client=fixtures.FakeGitHub([fixtures.ticket(OTHER)]))
        self.assertEqual((result["status"], result["issue"]), ("succeeded", OTHER))
        self.repeat_proof = automation.read_dispatch_review(self.outer, OTHER)
        return [self.repeat_pair(self.source_ticket, self.successor_ticket, self.source_proof, fixtures.FIRST_PATH),
                self.repeat_pair(self.repeat_parent, self.repeat_successor, self.repeat_proof, fixtures.SECOND_PATH)]

    def repeat_client(self, *, first=None, first_edge=None):
        rows = [self.source_ticket, first or self.successor_ticket, self.repeat_parent, self.repeat_successor]
        children = {SOURCE: [fixtures.related_ticket(SUCCESSOR, "open") if first_edge is None else first_edge],
                    OTHER: [fixtures.related_ticket(NEXT, "open")]}
        return fixtures.FakeGitHub(rows, children=children)

    def test_repeat_grants_advance_in_priority_and_reuse_each_source_once(self):
        grants = self.prepare_repeat()
        config = self.repeat_profile(grants)
        preview = automation.precheck(config, self.repeat_client())
        self.assertEqual(preview.get("issue"), SUCCESSOR, preview)
        self.assertFalse(self.claim.exists())
        first = automation.run(config, client=self.repeat_client())
        self.assertEqual((first["status"], first["issue"]), ("succeeded", SUCCESSOR))
        original_claim = self.claim.read_bytes()
        second = automation.run(automation.load_config(self.config_path), client=self.repeat_client())
        self.assertEqual((second["status"], second["issue"]), ("succeeded", NEXT))
        self.assertEqual(second["rework_exclusions"][SUCCESSOR], "already_dispatched")
        self.assertEqual(second["dispatch"]["rework"]["source_dispatch_id"], self.repeat_proof["input_identity"])
        self.assertEqual(self.claim.read_bytes(), original_claim)
        self.assertEqual(automation.read_dispatch_review(self.outer, SOURCE), self.source_proof)
        self.assertEqual(automation.read_dispatch_review(self.outer, OTHER), self.repeat_proof)
        self.assertEqual(automation.read_dispatch_review(self.outer, NEXT)["review_state"], "pending")

    def test_repeat_grant_rejects_wrong_hosted_edge_and_revision_then_advances(self):
        grants = self.prepare_repeat()
        foreign = dict(fixtures.related_ticket(SUCCESSOR, "open"), repository_url="https://api.github.com/repos/other/repo")
        wrong = dict(fixtures.related_ticket(SUCCESSOR, "open"), id=8888)
        for edge in (foreign, wrong):
            with self.subTest(edge=edge):
                blocked = automation.precheck(self.repeat_profile(grants[:1]), self.repeat_client(first_edge=edge))
                self.assertEqual(blocked["pm_exclusions"][SUCCESSOR], "rework_hosted_parent_mismatch")
                advanced = automation.precheck(self.repeat_profile(grants), self.repeat_client(first_edge=edge))
                self.assertEqual(advanced.get("issue"), NEXT, advanced)
        changed = dict(self.successor_ticket, body="New requirements after approval")
        blocked = automation.precheck(self.repeat_profile(grants[:1]), self.repeat_client(first=changed))
        self.assertEqual(blocked["pm_exclusions"][SUCCESSOR], "rework_successor_revision_changed")
        without_first = automation.precheck(self.repeat_profile(grants[1:]), self.repeat_client(first=changed))
        with_first = automation.precheck(self.repeat_profile(grants), self.repeat_client(first=changed))
        self.assertEqual(with_first.get("issue"), NEXT)
        self.assertEqual(with_first["input_identity"], without_first["input_identity"])
        self.assertFalse(self.claim.exists())

    def test_revoked_or_crashed_repeat_grant_never_falls_back_to_ordinary(self):
        grants = self.prepare_repeat()
        client_without_sources = fixtures.FakeGitHub([self.successor_ticket])
        missing = automation.precheck(self.repeat_profile([]), client_without_sources)
        self.assertEqual(missing["pm_exclusions"][SUCCESSOR], "rework_authority_missing")
        config = self.repeat_profile(grants)
        with patch.object(automation.dispatch, "reserve", side_effect=ValueError("stopped after durable claim")):
            with self.assertRaisesRegex(ValueError, "durable claim"):
                automation.run(config, client=self.repeat_client())
        saved_claim = self.claim.read_bytes()
        no_grant = automation.precheck(self.repeat_profile([], designated=()), client_without_sources)
        self.assertEqual(no_grant["pm_exclusions"][SUCCESSOR], "rework_claim_requires_authority")
        revoked = automation.run(self.repeat_profile(grants[1:]), client=self.repeat_client())
        self.assertEqual((revoked["status"], revoked["issue"]), ("succeeded", NEXT))
        self.assertEqual(revoked["rework_exclusions"][SUCCESSOR], "rework_claim_requires_authority")
        self.assertEqual(self.claim.read_bytes(), saved_claim)
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))
        restored = automation.run(self.repeat_profile(grants), client=self.repeat_client())
        self.assertEqual((restored["status"], restored["issue"]), ("succeeded", SUCCESSOR))
        self.assertEqual(self.claim.read_bytes(), saved_claim)

    def test_repeat_does_not_inherit_another_reservation_overlap(self):
        grants = self.prepare_repeat()
        overlapping = fixtures.roadmap_ticket(627, "in-review")
        automation.dispatch.reserve(self.outer, overlapping["number"], "2" * 64, self.base, "3" * 64,
                                    repository=self.source_proof["repository"], issue_id=overlapping["id"],
                                    scopes=[fixtures.FIRST_PATH])
        client = self.repeat_client()
        client.observations[0].append(overlapping)
        result = automation.run(self.repeat_profile(grants), client=client)
        self.assertEqual((result["status"], result["issue"]), ("succeeded", NEXT))
        self.assertEqual(result["rework_exclusions"][SUCCESSOR], "scope_owned_by_open_dispatch")
        self.assertFalse(self.claim.exists())

    def test_original_regular_file_scope_cannot_authorize_a_later_directory(self):
        _, grant = self.prepare_repeat()
        old_file = self.source / fixtures.SECOND_PATH
        old_file.unlink()
        old_file.mkdir()
        descendant = fixtures.SECOND_PATH + "/nested.py"
        (self.source / descendant).write_text("configured successor base file\n")
        self.git("add", "--", fixtures.SECOND_PATH)
        self.git("commit", "-qm", "Replace old reserved file with a directory")
        new_base = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", fixtures.BASE_REF, new_base)
        repeated = dict(grant, successor_base=new_base, scopes=[descendant])
        config = self.config({str(NEXT): [descendant]}, task_scope_rework_issues=[NEXT],
                             dispatch_rework_grants=[repeated])
        result = automation.precheck(config, self.repeat_client())
        self.assertEqual(result.get("pm_exclusions", {}).get(NEXT), "rework_scope_not_contained", result)
        legacy = {key: repeated[key] for key in rework.GRANT_FIELDS}
        for scope in (descendant, fixtures.SECOND_PATH):
            with self.subTest(scope=scope):
                config = self.config({str(NEXT): [scope]}, dispatch_rework=legacy)
                result = automation.precheck(config, self.repeat_client())
                self.assertEqual(result.get("pm_exclusions", {}).get(NEXT), "rework_scope_not_contained", result)
        self.assertIsNone(automation.dispatch.reservation(self.outer, NEXT))
        self.assertEqual(automation.read_dispatch_review(self.outer, OTHER), self.repeat_proof)

    def test_repeat_reobserves_the_direct_edge_before_creating_a_claim(self):
        grants = self.prepare_repeat()
        client = self.repeat_client()
        original_page = client.get_page

        def moving_parent(endpoint):
            if client.queue_reads == 2 and f"/{SOURCE}/sub_issues?" in endpoint:
                client.children[SOURCE] = [dict(fixtures.related_ticket(SUCCESSOR, "open"), id=8888)]
            return original_page(endpoint)

        client.get_page = moving_parent
        result = automation.run(self.repeat_profile(grants), client=client)
        self.assertEqual((result["status"], result["reason"]), ("skipped", "queue_changed"))
        self.assertFalse(self.claim.exists())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))
        self.assertIsNone(automation.dispatch.reservation(self.outer, NEXT))

    def test_unavailable_repeat_parent_lookup_does_not_block_another_grant(self):
        grants = self.prepare_repeat()
        config = self.repeat_profile(grants)
        client = self.repeat_client()
        original_page = client.get_page

        def unavailable_parent(endpoint):
            if f"/{SOURCE}/sub_issues?" in endpoint:
                raise ValueError("GitHub GET failed")
            return original_page(endpoint)

        client.get_page = unavailable_parent
        result = automation.run(config, client=client)
        self.assertEqual((result["status"], result["issue"]), ("succeeded", NEXT))
        self.assertEqual(result["rework_exclusions"][SUCCESSOR], "rework_hosted_parent_unavailable")
        self.assertFalse(self.claim.exists())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))

    def test_repeat_tracked_launcher_denies_row_revoked_after_runner_admission(self):
        grants = self.prepare_repeat()
        config = self.repeat_profile(grants)
        original_command = automation.runner._command
        original_profile = self.config_path.read_bytes()
        attempts = []

        def revoke_at_launch(argv, timeout, deadline, cancel, registry, key, **kwargs):
            if key == f"issue-{SUCCESSOR}:1":
                self.assertEqual(argv[3:5], ["trusted-launch", "--rework-fence"])
                profile = json.loads(original_profile)
                profile["dispatch_rework_grants"] = grants[1:]
                self.config_path.write_text(json.dumps(profile))
                attempts.append(key)
            return original_command(argv, timeout, deadline, cancel, registry, key, **kwargs)

        with patch.object(automation.runner, "_command", side_effect=revoke_at_launch):
            denied = automation.run(config, client=self.repeat_client())
        self.assertEqual((denied["status"], denied["issue"]), ("failed", SUCCESSOR))
        self.assertEqual(attempts, [f"issue-{SUCCESSOR}:1"])
        workspace = Path(denied["dispatch"]["workspace"])
        self.assertEqual((workspace / fixtures.FIRST_PATH).read_text(), "committed baseline\n")
        self.assertIsNone(automation.read_dispatch_review(self.outer, SUCCESSOR))
        self.assertEqual(automation.read_dispatch_review(self.outer, SOURCE), self.source_proof)
        self.config_path.write_bytes(original_profile)
        next_result = automation.run(automation.load_config(self.config_path), client=self.repeat_client())
        self.assertEqual((next_result["status"], next_result["issue"]), ("succeeded", NEXT))
        self.assertEqual(next_result["rework_exclusions"][SUCCESSOR], "dispatch_attempt_requires_review")

    def test_repeat_launch_denies_authority_revoked_during_sealed_proof_read(self):
        grants = self.prepare_repeat()
        config = self.repeat_profile(grants)
        preview = automation.precheck(config, self.repeat_client())
        with patch.object(automation.dispatch, "reserve", side_effect=ValueError("stopped after durable claim")):
            with self.assertRaisesRegex(ValueError, "durable claim"):
                automation.run(config, client=self.repeat_client())
        original_claim = self.claim.read_bytes()
        claim = json.loads(original_claim)
        plan = claim["plan"]
        calls = []

        def revoke_during_proof(issue):
            proof = automation.read_dispatch_review(self.outer, issue)
            calls.append(issue)
            self.repeat_profile(grants[1:])
            return proof

        with self.assertRaisesRegex(rework.ReworkBlocked, "rework_authority_changed"):
            rework.verify_launch(self.outer, rework.launch_fence(plan), preview["rework"], self.successor_ticket,
                                 self.base, claim["successor_dispatch_id"], claim["successor_task_identity"],
                                 revoke_during_proof, config_limit=automation.MAX_CONFIG_BYTES)
        self.assertEqual(calls, [SOURCE])
        self.assertEqual(self.claim.read_bytes(), original_claim)
        self.assertEqual(automation.read_dispatch_review(self.outer, SOURCE), self.source_proof)

    def profile(self, *, grant=True, successor_scopes=None):
        scopes = {str(SOURCE): ["gateway/contracts"], str(SUCCESSOR): successor_scopes or [fixtures.FIRST_PATH],
                  str(OTHER): [fixtures.SECOND_PATH]}
        extra = {"dispatch_rework": self.grant} if grant else {}
        return self.config(scopes, worker_paths={SOURCE: fixtures.FIRST_PATH, SUCCESSOR: fixtures.FIRST_PATH,
                                                OTHER: fixtures.SECOND_PATH}, **extra)

    def tracked_launch_profile(self):
        config = self.profile()
        self.worker_marker = self.fixture / "rework-worker-started"
        worker = """
import json
import os
from pathlib import Path
import sys

text = sys.stdin.read()
verified = json.loads(text.split('VERIFIED LOCAL LAUNCH CONTEXT:\\n', 1)[1].split('\\n\\nUNTRUSTED ISSUE JSON', 1)[0])
assert verified['launch_pid'] == os.getppid()
assert verified['dispatch']['rework']['source_dispatch_id'] == sys.argv[3]
Path(sys.argv[1]).write_text('started')
Path(sys.argv[2]).write_text('verified rework\\n')
"""
        argv = [sys.executable, "-B", str(Path(automation.__file__).resolve()), "trusted-launch",
                "--prompt", "{prompt}", "--", sys.executable, "-c", worker,
                str(self.worker_marker), fixtures.FIRST_PATH, self.identity]
        return self.config(config["task_scopes"], dispatch_rework=self.grant, coordinator_argv=argv)

    def client(self, *, source=None, successor=None, **kwargs):
        return fixtures.FakeGitHub([source or self.source_ticket, successor or self.successor_ticket], **kwargs)

    def test_verified_rework_uses_distinct_workspace_then_preserves_original_and_claim(self):
        source_receipt = self.outer / "dispatch-review-handoffs" / (self.identity + ".json")
        source_files = [source_receipt, self.document, self.decision, self.ack,
                        self.source_workspace / fixtures.FIRST_PATH,
                        self.outer / "reservations" / f"issue-{SOURCE}.json"]
        before = {path: path.read_bytes() for path in source_files}
        legacy = automation.precheck(self.profile(grant=False), self.client())
        self.assertEqual(legacy["pm_exclusions"][SUCCESSOR], "scope_owned_by_open_dispatch")
        config = self.profile()
        preview = automation.run(config, dry_run=True, client=self.client())
        self.assertEqual(preview["issue"], SUCCESSOR)
        self.assertEqual(preview["rework"]["rework_evidence_id"], self.grant["rework_evidence_id"])
        self.assertFalse(self.claim.exists())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))
        result = automation.run(config, client=self.client())
        self.assertEqual((result["status"], result["issue"]), ("succeeded", SUCCESSOR))
        self.assertNotEqual(result["input_identity"], self.identity)
        self.assertEqual(result["dispatch"]["rework"], preview["rework"])
        self.assertNotEqual(result["dispatch"]["workspace"], str(self.source_workspace))
        claim = json.loads(self.claim.read_bytes())
        self.assertEqual(claim["source_dispatch_id"], self.identity)
        self.assertEqual(claim["successor_dispatch_id"], result["input_identity"])
        worker_proof = automation.read_dispatch_review(self.outer, SUCCESSOR)
        self.assertEqual(worker_proof["review_state"], "pending")
        self.assertNotEqual(worker_proof["id"], self.source_proof["id"])
        self.assertEqual(automation.read_dispatch_review(self.outer, SOURCE), self.source_proof)
        claim_metadata = self.claim.stat()
        command = [
            sys.executable, "-B", "-c",
            "import json, sys; from tests.test_issue_dispatch import automation, FakeGitHub; "
            "print(json.dumps(automation.run(automation.load_config(sys.argv[1]), client=FakeGitHub(json.loads(sys.argv[2])))))",
            str(self.config_path), json.dumps([self.source_ticket, self.successor_ticket]),
        ]
        repeat = json.loads(subprocess.check_output(command, cwd=Path(__file__).resolve().parents[1]))
        self.assertEqual(repeat["pm_exclusions"][str(SUCCESSOR)], "already_dispatched")
        self.assertEqual(self.claim.stat().st_ino, claim_metadata.st_ino)
        self.assertEqual(json.loads(self.claim.read_bytes()), claim)
        self.assertEqual({path: path.read_bytes() for path in source_files}, before)
        self.assertFalse((self.fixture / "review-command-was-replayed").exists())

    def test_crash_after_exact_claim_can_resume_but_input_or_successor_cannot_change(self):
        config = self.profile()
        with patch.object(automation.dispatch, "reserve", side_effect=ValueError("simulated pre-reservation stop")):
            with self.assertRaisesRegex(ValueError, "simulated pre-reservation stop"):
                automation.run(config, client=self.client())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))
        original = self.claim.read_bytes()
        config = automation.load_config(self.config_path)
        changed = fixtures.ticket(SUCCESSOR, body="updated after the claim")
        refused = automation.run(config, client=self.client(successor=changed))
        self.assertEqual(refused["pm_exclusions"][SUCCESSOR], "rework_claim_conflict")
        changed = fixtures.ticket(OTHER)
        self.grant.update(successor_issue=OTHER, successor_issue_id=changed["id"])
        different = self.config({str(OTHER): [fixtures.FIRST_PATH]}, dispatch_rework=self.grant)
        refused = automation.run(different, client=self.client(successor=changed))
        self.assertEqual(refused["pm_exclusions"][OTHER], "rework_claim_conflict")
        self.assertEqual(self.claim.read_bytes(), original)
        successful = automation.run(config, client=self.client())
        self.assertEqual((successful["status"], successful["issue"]), ("succeeded", SUCCESSOR))
        self.assertEqual(self.claim.read_bytes(), original)

    def test_second_coordinator_cannot_claim_while_first_is_starting(self):
        config = self.profile()
        claimed, attempted = Event(), Event()
        original = rework.persist_claim

        def contender():
            if not claimed.wait(10):
                raise AssertionError("first coordinator did not publish its claim")
            try:
                with self.assertRaisesRegex(ValueError, "already running"):
                    automation.run(config, client=self.client())
            finally:
                attempted.set()

        def hold_after_claim(*args):
            original(*args)
            claimed.set()
            self.assertTrue(attempted.wait(10), "second coordinator did not attempt exclusive ownership")

        with ThreadPoolExecutor(max_workers=1) as executor:
            alternative = executor.submit(contender)
            with patch.object(rework, "persist_claim", side_effect=hold_after_claim):
                result = automation.run(config, client=self.client())
            alternative.result(timeout=10)
        self.assertEqual((result["status"], result["issue"]), ("succeeded", SUCCESSOR))
        self.assertEqual(len(list(self.claim.parent.glob("*.json"))), 1)

    def test_unbound_approval_stale_or_wrong_receipt_never_grants_scope(self):
        config = self.profile()
        ack = self.ack.read_bytes()
        self.ack.unlink()
        self.check_denial(config, "rework_acknowledgement_missing")
        legacy_ack = {"id": self.identity, "review_sha256": json.loads(ack)["review_sha256"]}
        self.ack.write_text(json.dumps(legacy_ack))
        self.check_denial(config, "rework_acknowledgement_unbound")
        self.acknowledge("approved")
        self.check_denial(self.profile(), "rework_decision_is_approval")
        self.acknowledge(binding_overrides={"review_id": "0" * 64})
        self.check_denial(self.profile(), "rework_evidence_stale_or_invalid")
        self.acknowledge()
        config = self.profile()
        self.document.write_text("Changed after acknowledgement\n")
        self.check_denial(config, "rework_evidence_stale_or_invalid")
        self.acknowledge()
        self.grant["rework_evidence_id"] = "0" * 64
        self.check_denial(self.profile(), "rework_evidence_stale_or_invalid")
        self.acknowledge()
        (self.source_workspace / fixtures.FIRST_PATH).write_text("Changed after sealing")
        self.check_denial(self.profile(), "rework_evidence_stale_or_invalid")

    def check_denial(self, config, reason, client=None):
        stopped = automation.run(config, client=client or self.client())
        self.assertEqual(stopped["pm_exclusions"][SUCCESSOR], reason)
        self.assertFalse(self.claim.exists())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))

    def test_ordinary_owner_leaf_dependency_fences_and_other_overlap_are_preserved(self):
        config = self.profile()
        self.check_denial(config, "another_owner",
                          self.client(successor=fixtures.ticket(SUCCESSOR, assignees=[{"login": "independent-owner"}])))
        self.check_denial(config, "open_sub_issues", self.client(children={SUCCESSOR: [fixtures.related_ticket(1, "open")]}))
        self.check_denial(config, "open_dependencies", self.client(blockers={SUCCESSOR: [fixtures.related_ticket(1, "open")]}))
        self.check_denial(self.profile(successor_scopes=["gateway"]), "rework_scope_not_contained")
        self.check_denial(config, "rework_source_not_open_or_reserved",
                          self.client(source=fixtures.ticket(SOURCE, state="closed")))
        self.check_denial(config, "rework_source_status_or_owner_changed",
                          self.client(source=fixtures.ticket(SOURCE, labels=[{"name": "status:in-progress"}])))
        self.check_denial(config, "rework_lineage_mismatch",
                          self.client(successor=fixtures.ticket(SUCCESSOR, id=99)))
        self.git("commit", "--allow-empty", "-qm", "Ref advanced after approval")
        self.git("update-ref", fixtures.BASE_REF, self.git("rev-parse", "HEAD").strip())
        self.check_denial(config, "rework_lineage_mismatch")
        self.git("update-ref", fixtures.BASE_REF, self.base)
        unrelated = fixtures.ticket(OTHER, labels=[{"name": "status:in-review"}])
        automation.dispatch.reserve(self.outer, OTHER, "1" * 64, self.base, "2" * 64,
                                    repository=self.source_proof["repository"], issue_id=unrelated["id"],
                                    scopes=[fixtures.FIRST_PATH])
        self.check_denial(config, "scope_owned_by_open_dispatch",
                          fixtures.FakeGitHub([self.source_ticket, self.successor_ticket, unrelated]))

    def test_invalid_rework_does_not_starve_ordinary_priority_or_release_source_globally(self):
        ordinary = fixtures.ticket(OTHER)
        client = fixtures.FakeGitHub([self.source_ticket, self.successor_ticket, ordinary])
        unrelated = self.config({str(SUCCESSOR): [fixtures.FIRST_PATH], str(OTHER): [fixtures.FIRST_PATH]},
                                dispatch_rework=self.grant, priority_issue_numbers=[OTHER])
        preview = automation.precheck(unrelated, client)
        self.assertEqual(preview["issue"], SUCCESSOR)
        self.ack.unlink()
        result = automation.run(self.profile(), client=client)
        self.assertEqual((result["status"], result["issue"]), ("succeeded", OTHER))
        self.assertFalse(self.claim.exists())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))

    def test_review_drift_between_first_and_second_queue_observations_never_claims(self):
        config = self.profile()
        client = self.client()
        original = client.get_page

        def mutate_after_first_queue(endpoint):
            if "state=open" in endpoint and client.queue_reads == 1:
                self.document.write_text("Drift between scheduler observations\n")
            return original(endpoint)

        with patch.object(client, "get_page", side_effect=mutate_after_first_queue):
            result = automation.run(config, client=client)
        self.assertEqual(result["reason"], "queue_changed")
        self.assertFalse(self.claim.exists())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))

    def test_postclaim_evidence_drift_is_caught_before_reservation(self):
        config = self.profile()
        original_document = self.document.read_bytes()
        persist = rework.persist_claim

        def mutate_after_claim(*args):
            persist(*args)
            self.document.write_text("Changed after exclusive claim\n")

        with patch.object(rework, "persist_claim", side_effect=mutate_after_claim):
            paused = automation.run(config, client=self.client())
        self.assertEqual((paused["status"], paused["reason"]), ("skipped", "rework_evidence_stale_or_invalid"))
        self.assertTrue(self.claim.is_file())
        self.assertIsNone(automation.dispatch.reservation(self.outer, SUCCESSOR))
        self.assertFalse((self.outer / "worktrees" / f"issue-{SUCCESSOR}").exists())
        original_claim = self.claim.read_bytes()
        self.document.write_bytes(original_document)
        result = automation.run(config, client=self.client())
        self.assertEqual((result["status"], result["issue"]), ("succeeded", SUCCESSOR))
        self.assertEqual(self.claim.read_bytes(), original_claim)

    def test_ack_removed_after_publishing_inputs_never_invokes_runner_and_can_resume(self):
        config = self.tracked_launch_profile()
        original_ack = self.ack.read_bytes()
        original_write = automation._write

        def revoke_after_manifest(path, data):
            original_write(path, data)
            if path.parent.name == "inputs" and path.suffix == ".json":
                self.ack.unlink()

        with patch.object(automation, "_write", side_effect=revoke_after_manifest), patch.object(automation.runner, "run") as runner:
            paused = automation.run(config, client=self.client())
            runner.assert_not_called()
        self.assertEqual((paused["status"], paused["reason"]), ("skipped", "rework_acknowledgement_missing"))
        self.assertFalse(self.worker_marker.exists())
        saved = automation.dispatch.reservation(self.outer, SUCCESSOR)
        self.assertIsNotNone(saved)
        claimed = self.claim.read_bytes()
        self.assertTrue((self.outer / "inputs" / (saved["input_identity"] + ".json")).is_file())
        self.ack.write_bytes(original_ack)
        result = automation.run(config, client=self.client())
        self.assertEqual((result["status"], result["issue"], result["input_identity"]),
                         ("succeeded", SUCCESSOR, saved["input_identity"]))
        self.assertTrue(self.worker_marker.is_file())
        self.assertEqual(self.claim.read_bytes(), claimed)
        self.assertEqual(automation.read_dispatch_review(self.outer, SOURCE), self.source_proof)

    def assert_actual_launcher_denies(self, artifact):
        config = self.tracked_launch_profile()
        original_command = automation.runner._command
        removed = []

        def revoke_at_launch(argv, timeout, deadline, cancel, registry, key, **kwargs):
            if key == f"issue-{SUCCESSOR}:1":
                self.assertEqual(argv[3:5], ["trusted-launch", "--rework-fence"])
                self.assertEqual(argv.count("trusted-launch"), 1)
                removed.append(artifact.read_bytes())
                artifact.unlink()
            return original_command(argv, timeout, deadline, cancel, registry, key, **kwargs)

        with patch.object(automation.runner, "_command", side_effect=revoke_at_launch):
            held = automation.run(config, client=self.client())
        self.assertEqual((held["status"], held["issue"]), ("failed", SUCCESSOR))
        self.assertEqual(len(removed), 1)
        self.assertFalse(self.worker_marker.exists())
        self.assertIsNone(automation.read_dispatch_review(self.outer, SUCCESSOR))
        saved = automation.dispatch.reservation(self.outer, SUCCESSOR)
        self.assertEqual(held["input_identity"], saved["input_identity"])
        artifact.write_bytes(removed[0])
        with patch.object(automation.runner, "run") as runner:
            retry = automation.run(config, client=self.client())
            runner.assert_not_called()
        self.assertEqual(retry["pm_exclusions"][SUCCESSOR], "dispatch_attempt_requires_review")
        self.assertEqual(automation.dispatch.reservation(self.outer, SUCCESSOR), saved)
        self.assertEqual(automation.read_dispatch_review(self.outer, SOURCE), self.source_proof)

    def test_tracked_launcher_denies_ack_revoked_after_runner_admission(self):
        self.assert_actual_launcher_denies(self.ack)

    def test_tracked_launcher_denies_claim_removed_after_runner_admission(self):
        self.assert_actual_launcher_denies(self.claim)


if __name__ == "__main__":
    unittest.main()
