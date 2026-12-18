"""Exercise one candidate against real synthetic scheduled dispatch and PM artifacts."""

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests import test_issue_dispatch as fixtures
from tools import issue_review_handoff as review


class ReviewHandoffTests(unittest.TestCase):
    git = fixtures.DispatchTests.git
    config = fixtures.DispatchTests.config

    def setUp(self):
        fixtures.DispatchTests.setUp(self)
        self.outer = self.state_dir / "issue-automation"
        self.pm_home = self.fixture / "independent PM"
        self.reviews = self.pm_home / "pm-reviews"
        self.acks = self.pm_home / "pm-acknowledged"
        self.reviews.mkdir(parents=True, mode=0o700)
        self.acks.mkdir(mode=0o700)
        self.first_path = self.source / fixtures.FIRST_PATH

    def seal(self, *, worker=None):
        overrides = {"coordinator_argv": [sys.executable, "-c", worker]} if worker else {}
        if worker:
            overrides["coordinator_argv"].append("{prompt}")
        config = self.config(**overrides)
        report = "\nimport sys, pathlib\npathlib.Path(sys.argv[1]).with_suffix('.last.md').write_text('Finished')\n"
        config["coordinator_argv"][2] += report
        result = fixtures.automation.run(config, client=fixtures.FakeGitHub([fixtures.ticket(fixtures.FIRST)]))
        self.assertEqual(result["status"], "succeeded", result)
        self.proof = fixtures.automation.read_dispatch_review(self.outer, fixtures.FIRST)
        identity = self.proof["input_identity"]
        self.review_path = self.reviews / (identity + ".md")
        self.decision_path = self.reviews / (identity + ".json")
        self.ack_path = self.acks / (identity + ".json")
        self.worker_file = self.outer / "worktrees" / f"issue-{fixtures.FIRST}" / fixtures.FIRST_PATH

    def acknowledge(self, *, verdict="approved", commands=None, binding_override=None):
        proof = self.proof
        identity = proof["input_identity"]
        binding = {key: proof[key] for key in ("base", "terminal_evidence_sha256", "worker_report_sha256")}
        binding.update(review_id=proof["id"], changes_sha256=fixtures.automation._digest(proof["changes"]))
        binding.update(binding_override or {})
        decision = {"schema": "jjamtong.pm-dispatch-review-decision.v1", "id": identity, "binding": binding,
                    "verdict": verdict, "commands": commands or [{"argv": ["python3", "-m", "unittest"], "exit_code": 0}]}
        self.review_path.write_text("Synthetic independent review\n")
        self.decision_path.write_text(json.dumps(decision, indent=2) + "\n")
        ack = {"id": identity, "verdict": verdict, "review_sha256": review._sha(self.review_path.read_bytes()),
               "decision_sha256": review._sha(self.decision_path.read_bytes())}
        self.ack_path.write_text(json.dumps(ack))

    def commit(self, *, content=None, mode=None, extra=False):
        self.git("checkout", "-q", "--detach", self.base)
        self.first_path.write_bytes(content if content is not None else self.worker_file.read_bytes())
        self.first_path.chmod(mode if mode is not None else 0o644)
        if extra:
            (self.source / fixtures.SECOND_PATH).write_text("unreviewed change\n")
        return self.commit_worktree()

    def commit_worktree(self):
        self.git("add", "--all")
        self.git("commit", "-qm", "Exact candidate")
        return self.git("rev-parse", "HEAD").strip()

    def inspect(self, head, *, base=None):
        return review.inspect_candidate(self.source, self.outer, self.pm_home, fixtures.FIRST, base or self.base, head)

    def test_exact_seal_and_ack_match_in_fresh_cli_without_publication_or_verifier_execution(self):
        self.seal()
        head = self.commit()
        marker = self.fixture / "forged-verifier-ran"
        command = {"argv": [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"], "exit_code": 0}
        self.acknowledge(commands=[command])
        snapshots = {path: path.read_bytes() for path in [self.review_path, self.decision_path, self.ack_path,
                     self.outer / "dispatch-review-handoffs" / (self.proof["input_identity"] + ".json")]}
        cli = Path(review.__file__).resolve()
        cmd = [sys.executable, "-B", str(cli), "--source", str(self.source), "--outer-state", str(self.outer),
               "--pm-home", str(self.pm_home), "--issue", str(fixtures.FIRST), "--base", self.base, "--head", head]
        first = subprocess.run(cmd, cwd=self.fixture, capture_output=True)
        self.assertEqual(first.returncode, 1, first.stderr)
        first = first.stdout
        self.assertEqual(first, subprocess.run(cmd, cwd=self.pm_home, capture_output=True).stdout)
        result = json.loads(first)
        self.assertEqual(result, self.inspect(head))
        self.assertEqual((result["status"], result["reason"], result["candidate_match"], result["pm_acknowledgement"]),
                         ("pending", "independent_verifier_evidence_unavailable", True, "matched"))
        self.assertEqual((result["review_id"], result["head"], result["base"]), (self.proof["id"], head, self.base))
        self.assertFalse(marker.exists())
        for path, payload in snapshots.items():
            self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), head)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def verify(self, head, commands, **options):
        return review.verify_candidate(self.source, self.outer, self.pm_home, fixtures.FIRST,
                                       self.base, head, commands, **options)

    def test_real_commands_recheck_exact_candidate_and_reject_missing_terminal_record(self):
        self.seal()
        head = self.commit()
        self.first_path.write_text("unsaved local edits\n")
        commands = [["git", "diff", "--check", "HEAD^", "HEAD"],
                    [sys.executable, "-c", "import os, pathlib; assert 'UNRELATED_SENTINEL' not in os.environ; "
                     f"assert pathlib.Path({fixtures.FIRST_PATH!r}).read_bytes() == {self.worker_file.read_bytes()!r}"]]
        self.acknowledge(commands=[{"argv": argv, "exit_code": 0} for argv in commands])
        self.assertEqual(self.verify(head, commands[::-1])["reason"], "trusted_verification_commands_mismatch")
        self.assertFalse((self.pm_home / "pm-verifications").exists())
        with patch.dict("os.environ", UNRELATED_SENTINEL="must not reach the verifier"):
            result = self.verify(head, commands)
        self.assertEqual(result["status"], "eligible", result)
        self.assertEqual(self.first_path.read_text(), "unsaved local edits\n")
        self.assertEqual(result, self.inspect(head))
        with patch.object(review.runner, "run") as execute:
            self.assertEqual(result, self.verify(head, commands))
            execute.assert_not_called()
        cmd = [sys.executable, "-B", review.__file__, "--source", str(self.source), "--outer-state", str(self.outer),
               "--pm-home", str(self.pm_home), "--issue", str(fixtures.FIRST), "--base", self.base, "--head", head]
        self.assertEqual(json.loads(subprocess.check_output(cmd, cwd=self.fixture)), result)
        other = self.git("commit-tree", head + "^{tree}", "-p", self.base, "-m", "same files, other head").strip()
        self.assertEqual(self.inspect(other)["status"], "pending")
        folder = self.pm_home / "pm-verifications" / result["verification_id"]
        state = folder / "1/state.json"
        previous = state.read_bytes()
        record = json.loads(previous)
        record["run"]["dry_run"] = True
        state.write_text(json.dumps(record))
        self.assertEqual(self.inspect(head)["reason"], "independent_verifier_evidence_invalid")
        state.write_bytes(previous)
        evidence = next((folder / "1/evidence").glob("*.json"))
        saved = evidence.read_bytes()
        evidence.write_bytes(saved.replace(b'"exit_code":0', b'"exit_code":9'))
        self.assertEqual(self.inspect(head)["reason"], "independent_verifier_evidence_invalid")
        evidence.unlink()
        self.assertEqual(self.inspect(head)["status"], "blocked")

    def test_nonzero_exit_and_interruption_never_publish_eligibility(self):
        self.seal()
        head = self.commit()
        argv = [sys.executable, "-c", "raise SystemExit(5)"]
        self.acknowledge(commands=[{"argv": argv, "exit_code": 0}])
        self.assertEqual(self.verify(head, [argv])["reason"], "independent_verification_failed")
        self.assertEqual(self.inspect(head)["status"], "pending")
        with patch.object(review.runner, "run") as execute:
            self.assertEqual(self.verify(head, [argv])["reason"], "verification_in_progress_or_interrupted")
            execute.assert_not_called()
        self.assertFalse(list(self.pm_home.rglob("seal.json")))

    def test_terminal_evidence_removed_during_dispatch_recheck_blocks_same_read(self):
        self.seal()
        head = self.commit()
        command = ["git", "diff", "--check", "HEAD^", "HEAD"]
        self.acknowledge(commands=[{"argv": command, "exit_code": 0}])
        verified = self.verify(head, [command])
        self.assertEqual(verified["status"], "eligible")
        folder = self.pm_home / "pm-verifications" / verified["verification_id"]
        evidence = next((folder / "0/evidence").glob("*.json"))
        read = review.automation.read_dispatch_review

        def expire(*args):
            if dispatch_read.call_count == 2:
                evidence.unlink()
            return read(*args)

        with patch.object(review.automation, "read_dispatch_review", side_effect=expire) as dispatch_read:
            result = self.inspect(head)
        self.assertEqual(dispatch_read.call_count, 2)
        self.assertEqual((result["status"], result["reason"]), ("blocked", "independent_verifier_evidence_changed"))
        self.assertEqual(self.inspect(head)["status"], "blocked")

    def test_acknowledgement_removed_during_final_candidate_check_blocks_approval(self):
        self.seal()
        head = self.commit()
        command = ["git", "diff", "--check", "HEAD^", "HEAD"]
        self.acknowledge(commands=[{"argv": command, "exit_code": 0}])
        self.assertEqual(self.verify(head, [command])["status"], "eligible")
        check = review._candidate_check

        def remove_ack(*args):
            if candidate.call_count == 2:
                self.ack_path.unlink()
            return check(*args)

        with patch.object(review, "_candidate_check", side_effect=remove_ack) as candidate:
            result = self.inspect(head)
        self.assertEqual(candidate.call_count, 2)
        self.assertEqual((result["status"], result["reason"]), ("blocked", "independent_pm_review_changed"))
        self.assertEqual(self.inspect(head)["status"], "pending")

    def test_bound_checks_cannot_publish_on_worktree_drift_or_timeout(self):
        self.seal()
        head = self.commit()
        for code, reason in (("import time; time.sleep(10)", "independent_verification_failed"),
                             (f"open({fixtures.FIRST_PATH!r}, 'w').close()", "verification_inputs_changed")):
            with self.subTest(reason=reason):
                argv = [sys.executable, "-c", code]
                self.acknowledge(commands=[{"argv": argv, "exit_code": 0}])
                result = self.verify(head, [argv], timeout=1 if "sleep" in code else 30)
                self.assertEqual(result["reason"], reason, result)
                self.assertNotEqual(self.inspect(head)["status"], "eligible")
        self.assertFalse(list(self.pm_home.rglob("seal.json")))

    def test_stale_content_mode_extra_path_base_and_ancestry(self):
        self.seal()
        self.acknowledge()
        for options, reason in (
            ({"content": b"wrong bytes\n"}, "candidate_content_mismatch"),
            ({"mode": 0o755}, "candidate_mode_mismatch"),
            ({"extra": True}, "candidate_paths_mismatch"),
        ):
            with self.subTest(reason=reason):
                result = self.inspect(self.commit(**options))
                self.assertEqual((result["status"], result["reason"]), ("blocked", reason))
                self.assertNotIn("pm_acknowledgement", result)
        self.git("checkout", "-q", "--detach", self.base)
        (self.source / fixtures.SECOND_PATH).write_bytes(self.worker_file.read_bytes())
        unrelated = self.commit_worktree()
        self.assertEqual(self.inspect(unrelated)["reason"], "candidate_paths_mismatch")
        head = self.commit()
        self.assertEqual(self.inspect(head, base=head)["reason"], "candidate_base_mismatch")
        self.git("commit", "--allow-empty", "-qm", "Intervening ancestry")
        descendant = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(self.inspect(descendant)["reason"], "candidate_parent_mismatch")

    def test_unordered_git_tree_rejected_even_with_exact_file_projection(self):
        self.seal()
        self.acknowledge()
        head = self.commit()
        root = self.git("rev-parse", head + "^{tree}").strip()
        payload = subprocess.check_output(["git", "cat-file", "tree", root], cwd=self.source)
        entries, at = [], 0
        while at < len(payload):
            end = payload.index(b"\0", at) + 1 + len(root) // 2
            entries.append(payload[at:end])
            at = end
        malformed = subprocess.check_output(["git", "hash-object", "-t", "tree", "--literally", "-w", "--stdin"],
                                            input=b"".join(reversed(entries)), cwd=self.source).decode().strip()
        candidate = self.git("commit-tree", malformed, "-p", self.base, "-m", "Malformed candidate").strip()
        result = self.inspect(candidate)
        self.assertEqual((result["status"], result["reason"]), ("blocked", "candidate_git_invalid"))

    def test_add_delete_and_executable_paths_match_independently_of_candidate_worktree(self):
        added = "gateway/contracts/run checks.sh"
        worker = (f"from pathlib import Path\nPath({fixtures.FIRST_PATH!r}).unlink()\n"
                  f"path = Path({added!r})\npath.write_bytes(b'echo good\\n')\npath.chmod(0o755)\n")
        self.seal(worker=worker)
        self.acknowledge()
        self.first_path.unlink()
        path = self.source / added
        path.write_bytes(b"echo good\n")
        path.chmod(0o755)
        head = self.commit_worktree()
        path.write_bytes(b"uncommitted candidate worktree bytes\n")
        path.chmod(0o644)
        result = self.inspect(head)
        self.assertEqual(result["reason"], "independent_verifier_evidence_unavailable")
        self.assertTrue(result["candidate_match"])
        self.assertEqual(path.read_bytes(), b"uncommitted candidate worktree bytes\n")
        self.git("restore", "--", added)
        self.git("checkout", "-q", "--detach", self.base)
        self.first_path.unlink()
        path.symlink_to("../elsewhere")
        link_commit = self.commit_worktree()
        self.assertEqual(self.inspect(link_commit)["reason"], "candidate_mode_mismatch")

    def test_missing_rework_stale_binding_and_exact_ack_digests(self):
        self.assertEqual(self.inspect(self.base)["reason"], "sealed_dispatch_unavailable")
        self.seal()
        head = self.commit()
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_unavailable")
        self.acknowledge(verdict="rework")
        result = self.inspect(head)
        self.assertEqual((result["status"], result["reason"]), ("blocked", "independent_pm_rework"))
        self.acknowledge(binding_override={"terminal_evidence_sha256": "0" * 64})
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_invalid")
        self.acknowledge()
        self.review_path.write_text("Different review\n")
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_invalid")
        self.acknowledge()
        self.decision_path.write_bytes(self.decision_path.read_bytes() + b" ")
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_invalid")
        self.acknowledge()
        ack = json.loads(self.ack_path.read_bytes())
        ack.pop("decision_sha256")
        ack.pop("verdict")
        self.ack_path.write_text(json.dumps(ack))
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_invalid")

    def test_drift_during_review_and_scheduled_worktree_drift_are_blocked(self):
        self.seal()
        self.acknowledge()
        head = self.commit()
        first = review.rework._pm_bytes(self.pm_home, self.proof["input_identity"])
        with patch.object(review.rework, "_pm_bytes", side_effect=[first, (*first[:2], b"{}")]):
            self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_changed")
        original = review.automation.read_dispatch_review
        with patch.object(review.automation, "read_dispatch_review", side_effect=[self.proof, None]):
            self.assertEqual(self.inspect(head)["reason"], "sealed_dispatch_changed")
        self.assertIs(review.automation.read_dispatch_review, original)
        self.worker_file.write_text("scheduled snapshot changed after seal\n")
        self.assertEqual(self.inspect(head)["reason"], "sealed_dispatch_invalid")

    def test_pm_symlink_oversized_and_nonzero_approval_claim_do_not_match(self):
        self.seal()
        head = self.commit()
        self.acknowledge(commands=[{"argv": ["false"], "exit_code": 1}])
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_invalid")
        self.acknowledge()
        payload = self.ack_path.read_bytes()
        self.ack_path.write_bytes(payload + b" " * 1024)
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_invalid")
        self.ack_path.unlink()
        elsewhere = self.fixture / "other-file"
        elsewhere.write_bytes(payload)
        self.ack_path.symlink_to(elsewhere)
        self.assertEqual(self.inspect(head)["reason"], "independent_pm_review_invalid")


    def start(self, head, option, argv):
        cmd = [sys.executable, "-B", review.__file__, "--source", str(self.source), "--outer-state", str(self.outer),
               "--pm-home", str(self.pm_home), "--issue", str(fixtures.FIRST), "--base", self.base, "--head", head,
               option, json.dumps(argv)]
        result = subprocess.run(cmd, cwd=self.fixture, capture_output=True)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def test_nested_denial_survives_restart_and_separate_review_is_bound_to_the_same_head_once(self):
        self.seal()
        head = self.commit()
        denied = self.fixture / "not-executable"
        denied.write_text("#!/bin/sh\nexit 0\n")
        denied.chmod(0o600)
        self.assertEqual(self.start(head, "--nested-review", [str(denied)])["reason"], "nested_permission_denied")
        self.assertEqual(self.start(head, "--nested-review", [str(denied)])["reason"], "review_already_requested")
        marker = self.fixture / "reviewed"
        command = [sys.executable, "-c",
                   "import os,pathlib,json;record=json.loads(pathlib.Path(os.environ['JJAMTONG_REVIEW_BINDING']).read_text());"
                   f"assert record['head']=={head!r};pathlib.Path({str(marker)!r}).open('x').write(record['review_id'])"]
        other = self.git("commit-tree", head + "^{tree}", "-p", self.base, "-m", "new head").strip()
        self.assertEqual(self.start(other, "--separate-review", command)["reason"], "no_matching_review_handoff")
        self.assertFalse(marker.exists())
        directory = self.pm_home / "pm-review-starts" / self.proof["id"] / "nested"
        evidence = next((directory / "evidence").glob("*.json"))
        saved = evidence.read_bytes()
        evidence.unlink()
        self.assertEqual(self.start(head, "--separate-review", command)["reason"], "no_matching_review_handoff")
        self.assertFalse(marker.exists())
        evidence.write_bytes(saved)
        self.assertEqual(self.start(head, "--separate-review", command)["reason"], "review_command_finished")
        self.assertEqual(marker.read_text(), self.proof["id"])
        self.assertEqual(self.start(head, "--separate-review", command)["reason"], "review_already_requested")
        self.assertEqual(self.inspect(head)["status"], "pending")
        checks = [["git", "diff", "--check", "HEAD^", "HEAD"]]
        self.acknowledge(commands=[{"argv": checks[0], "exit_code": 0}])
        self.assertEqual(self.verify(head, checks)["status"], "eligible")
        self.assertEqual(self.proof, fixtures.automation.read_dispatch_review(self.outer, fixtures.FIRST))

    def test_review_failure_or_interrupted_claim_does_not_launch_another_reviewer(self):
        self.seal()
        head = self.commit()
        failed = [sys.executable, "-c", "raise SystemExit(2)"]
        self.assertEqual(self.start(head, "--nested-review", failed)["reason"], "review_command_failed")
        self.assertEqual(self.start(head, "--separate-review", failed)["reason"], "no_matching_review_handoff")
        folder = self.pm_home / "pm-review-starts" / self.proof["id"]
        (folder / "nested.json").unlink()
        self.assertEqual(self.start(head, "--separate-review", failed)["reason"], "nested_outcome_unknown")
        self.assertEqual(self.start(head, "--nested-review", failed)["reason"], "review_already_requested")


if __name__ == "__main__":
    unittest.main()
