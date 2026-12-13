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
SOURCE, SUCCESSOR, OTHER = fixtures.FIRST, fixtures.SECOND, 625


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
        proof = self.source_proof
        binding = {"review_id": proof["id"], "base": proof["base"], "changes_sha256": digest(proof["changes"]),
                   "terminal_evidence_sha256": proof["terminal_evidence_sha256"],
                   "worker_report_sha256": proof["worker_report_sha256"]}
        binding.update(binding_overrides or {})
        marker = self.fixture / "review-command-was-replayed"
        decision = {"schema": "jjamtong.pm-dispatch-review-decision.v1", "id": self.identity, "binding": binding,
                    "verdict": verdict, "commands": [{"argv": ["sh", "-c", f"touch {marker}"], "exit_code": 0}]}
        self.document.write_text("Independent review for synthetic predecessor\n")
        self.decision.write_text(json.dumps(decision, sort_keys=True, indent=2))
        ack = {"id": self.identity, "verdict": verdict,
               "review_sha256": hashlib.sha256(self.document.read_bytes()).hexdigest(),
               "decision_sha256": hashlib.sha256(self.decision.read_bytes()).hexdigest()}
        self.ack.write_text(json.dumps(ack))
        self.grant["rework_evidence_id"] = digest({
            "schema": "jjamtong.pm-rework-evidence.v1", "repository": proof["repository"],
            "source_dispatch_id": self.identity, "source_review_binding": binding,
            "review_sha256": ack["review_sha256"], "decision_sha256": ack["decision_sha256"],
        })
        self.assertFalse(marker.exists())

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
