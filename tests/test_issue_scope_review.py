"""Exercise the independent reviewer with real slot receipts and a synthetic queue."""

from contextlib import contextmanager, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from tests import test_issue_scope_cycle as fixtures
from tools import issue_scope_review as review


class ScopeReviewTests(unittest.TestCase):
    def setUp(self):
        self.cycle = fixtures.ScopeCycleTests()
        self.addCleanup(self.cycle.doCleanups)
        self.cycle.setUp()
        self.clock = fixtures.SLOT + 5
        patcher = patch.object(time, "time", side_effect=lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.profile = self.cycle.profile
        self.catalog = self.cycle.local / "scope-review-catalog.json"
        self.reviewer_path = self.cycle.local / "synthetic-codex"
        config = json.loads(self.profile.read_bytes())
        config["scope_preflight"] = {"receipts_dir": str(self.cycle.receipts), "review_dir": str(self.cycle.inbox),
                                     "current_pointer": str(self.cycle.pointer), "release": fixtures.RELEASE,
                                     "review_authority": {"catalog": str(self.catalog), "reviewer": str(self.reviewer_path),
                                                          "model": "test-review-role"}}
        self.cycle.write_json(self.profile, config)
        self.client = self.cycle.client()
        self.entry = {"issue": self.cycle.issue["number"], "issue_id": self.cycle.issue["id"],
                      "issue_sha256": review.promotion.issue_revision(self.cycle.issue), "paths": [fixtures.SECOND_PATH],
                      "acceptance": "The second module reports a version without changing the first module.",
                      "verification": "Compare the second module with and without a version using synthetic inputs."}
        self.catalog_data = {"schema": review.promotion.CATALOG_SCHEMA, "repository": "sample-org/sample-project",
                             "entries": [self.entry]}
        self.cycle.write_json(self.catalog, self.catalog_data)
        self.observe()

    def observe(self):
        with patch.object(review.automation, "GhClient", return_value=self.client):
            result = review.automation._run_scope_preflight(str(self.profile), review.automation.load_config(self.profile))
        summary = result[0]
        if summary["status"] in ("awaiting_review", "awaiting_approval"):
            candidate_path = self.cycle.receipts / (summary["candidate_id"] + ".json")
            self.candidate = json.loads(candidate_path.read_bytes())
        return summary

    def invoke(self, *, codex=None, release=fixtures.RELEASE):
        return review.run(self.profile, release, independent=codex is not None)

    @staticmethod
    def verdict(codex, model, request, timeout):
        return {"candidate_id": request["candidate_id"], "review_sha256": request["review_sha256"],
                "verdict": "approve", "reason": "The operator scope isolates the second module."}

    def record(self, suffix):
        config = review.automation.load_config(self.profile)
        binding = review.promotion.broker_decision_binding(config, self.entry)
        stem = review.promotion.broker_record_stem(self.candidate["id"], binding)
        return self.cycle.inbox / (stem + "." + suffix + ".json")

    def test_inspect_reads_current_slot_without_issuing_review_or_approval(self):
        original = self.profile.read_bytes()
        with patch.object(review, "_reviewer") as reviewer:
            result = self.invoke()
        self.assertEqual(result["status"], "reviewable")
        self.assertEqual(result["paths"], [fixtures.SECOND_PATH])
        self.assertEqual(self.profile.read_bytes(), original)
        self.assertEqual(list(self.cycle.inbox.iterdir()), [])
        reviewer.assert_not_called()

    def test_approval_exact_bytes_survives_replay_and_coordinator_applies_scope(self):
        original = self.profile.read_bytes()
        with patch.object(review, "_reviewer", side_effect=self.verdict) as reviewer:
            first = self.invoke(codex=sys.executable)
            second = self.invoke(codex=sys.executable)
        reviewer.assert_called_once()
        request = reviewer.call_args.args[2]
        self.assertNotIn("outside.txt", repr(request))
        self.assertEqual(request["paths"], [fixtures.SECOND_PATH])
        self.assertEqual(first["status"], "approved")
        self.assertEqual(second["status"], "already_approved")
        review_bytes = self.record("review").read_bytes()
        approval = json.loads(self.record("approval").read_bytes())
        self.assertEqual(approval, {"schema": review.promotion.APPROVAL_SCHEMA, "decision": "approved",
                                    "review_sha256": hashlib.sha256(review_bytes).hexdigest()})
        self.assertEqual(self.profile.read_bytes(), original)

        self.clock += fixtures.cycle.SLOT_SECONDS
        self.assertEqual(self.observe()["status"], "applied")
        scopes = json.loads(self.profile.read_bytes())["task_scopes"]
        self.assertEqual(scopes, {str(fixtures.FIRST): [fixtures.FIRST_PATH], str(fixtures.SECOND): [fixtures.SECOND_PATH]})
        self.assertEqual(json.loads(self.profile.read_bytes())["task_scope_file_issues"], [fixtures.SECOND])

    def test_unregistered_first_candidate_does_not_starve_another_roadmap(self):
        alternate_root = 904
        unregistered = fixtures.roadmap_ticket(513, "backlog", parent=alternate_root)
        alternate = fixtures.roadmap_ticket(alternate_root, "backlog", kind="story", children=1)
        config = json.loads(self.profile.read_bytes())
        config["roadmap_root_issue_numbers"] = [alternate_root, fixtures.ROOT]
        config["priority_issue_numbers"] = [unregistered["number"], fixtures.FIRST]
        self.cycle.write_json(self.profile, config)
        hosted = [self.cycle.root, self.cycle.first, self.cycle.issue, alternate, unregistered]
        children = {fixtures.ROOT: [self.cycle.first, self.cycle.issue], alternate_root: [unregistered]}
        for order in (hosted, list(reversed(hosted))):
            self.client = fixtures.FakeGitHub(order, children=children)
            self.clock += fixtures.cycle.SLOT_SECONDS
            observation = self.observe()
            self.assertEqual(observation["issue"], fixtures.SECOND)
            self.assertEqual(observation["scope_exclusions"], {unregistered["number"]: "no_exact_operator_scope"})
            self.assertEqual(self.invoke()["status"], "reviewable")
        manual = review.promotion.discover_scope(self.profile, client=self.client)
        self.assertEqual(manual["issue"], unregistered["number"])

    def test_unrelated_catalog_changes_preserve_pending_verdict(self):
        with patch.object(review, "_reviewer", side_effect=self.verdict) as reviewer:
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
            records = {path: (path.stat().st_ino, path.read_bytes()) for path in self.cycle.inbox.iterdir()}
            other = dict(self.entry, issue=999, issue_id=99999, issue_sha256="9" * 64)
            self.catalog_data["entries"] = [other, self.entry]
            self.cycle.write_json(self.catalog, self.catalog_data)
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "already_approved")
            self.catalog_data["entries"].reverse()
            self.cycle.write_json(self.catalog, self.catalog_data)
            self.clock += fixtures.cycle.SLOT_SECONDS
            self.assertEqual(self.observe()["status"], "applied")
        reviewer.assert_called_once()
        self.assertEqual({path: (path.stat().st_ino, path.read_bytes()) for path in self.cycle.inbox.iterdir()}, records)

    def test_relevant_catalog_change_uses_new_decision_and_preserves_old_evidence(self):
        with patch.object(review, "_reviewer", side_effect=self.verdict) as reviewer:
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
            records = {path: (path.stat().st_ino, path.read_bytes()) for path in self.cycle.inbox.iterdir()}
            previous = self.candidate["id"]
            self.entry["verification"] = "Compare documented evidence when a version is unavailable and when it mismatches."
            self.cycle.write_json(self.catalog, self.catalog_data)
            self.clock += fixtures.cycle.SLOT_SECONDS
            self.assertEqual(self.observe()["status"], "awaiting_review")
            self.assertEqual(self.candidate["id"], previous)
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "already_approved")
            self.clock += fixtures.cycle.SLOT_SECONDS
            self.assertEqual(self.observe()["status"], "applied")
        self.assertEqual(reviewer.call_count, 2)
        self.assertEqual(len(list(self.cycle.inbox.iterdir())), 6)
        for path, identity in records.items():
            self.assertEqual((path.stat().st_ino, path.read_bytes()), identity)

    def test_current_issue_revision_and_stale_slot_fail_closed(self):
        changed = dict(self.cycle.issue, body="New body proposes changing an additional file.")
        self.client = self.cycle.client(issue=changed)
        self.clock += fixtures.cycle.SLOT_SECONDS
        with patch.object(review, "_reviewer") as reviewer:
            result = self.observe()
            self.assertEqual(result["status"], "no_scope_candidate")
            self.assertEqual(result["scope_exclusions"], {fixtures.SECOND: "no_exact_operator_scope"})
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "no_current_candidate")
        reviewer.assert_not_called()
        self.assertEqual(list(self.cycle.inbox.iterdir()), [])

    def test_wrong_verdict_wrong_release_and_catalog_drift_cannot_publish(self):
        def drift(*args):
            self.entry["verification"] = "Another policy version."
            self.cycle.write_json(self.catalog, self.catalog_data)
            return self.verdict(*args)

        with patch.object(review, "_reviewer", return_value={"verdict": "approve"}):
            with self.assertRaisesRegex(ValueError, "invalid independent"):
                self.invoke(codex=sys.executable)
        with patch.object(review, "_reviewer", side_effect=drift):
            with self.assertRaisesRegex(ValueError, "changed after independent"):
                self.invoke(codex=sys.executable)
        with self.assertRaisesRegex(ValueError, "pinned scheduled profile"):
            self.invoke(release="b" * 40)
        self.assertEqual(list(self.cycle.inbox.iterdir()), [])

    def test_rejection_is_durable_and_timeout_grants_nothing(self):
        with patch.object(review, "_reviewer", side_effect=subprocess.TimeoutExpired("reviewer", 1)):
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "reviewer_unavailable")
        self.assertEqual(list(self.cycle.inbox.iterdir()), [])

        def reject(*args):
            return dict(self.verdict(*args), verdict="reject", reason="Verification needs a discriminating failure case.")

        with patch.object(review, "_reviewer", side_effect=reject) as reviewer:
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "rejected")
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "rejected")
        reviewer.assert_called_once()
        self.assertEqual(list(self.cycle.inbox.iterdir()), [self.record("decision")])

    def test_unrelated_approval_is_untouched_and_interrupted_publish_resumes(self):
        unexpected = self.record("approval")
        unexpected.write_bytes(b'{"decision":"approved"}\n')
        with patch.object(review, "_reviewer") as reviewer:
            with self.assertRaisesRegex(ValueError, "unrelated approval"):
                self.invoke(codex=sys.executable)
        reviewer.assert_not_called()
        self.assertEqual(unexpected.read_bytes(), b'{"decision":"approved"}\n')
        unexpected.unlink()

        link = os.link

        def fail_approval(src, dst, *args, **kwargs):
            if dst.endswith(".approval.json"):
                raise OSError("synthetic fault before last publication")
            return link(src, dst, *args, **kwargs)

        with patch.object(review, "_reviewer", side_effect=self.verdict) as reviewer:
            with patch.object(os, "link", side_effect=fail_approval):
                with self.assertRaisesRegex(OSError, "synthetic fault"):
                    self.invoke(codex=sys.executable)
            self.assertTrue(self.record("review").exists())
            self.assertTrue(self.record("decision").exists())
            self.assertFalse(self.record("approval").exists())
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
        reviewer.assert_called_once()

    def test_separate_process_receives_only_the_bounded_role_request(self):
        reviewer = self.reviewer_path
        reviewer.write_text(f"#!{sys.executable}\n" + """
import json, os, sys
from pathlib import Path
assert sys.argv[1:5] == ['exec', '-c', 'approval_policy="never"', '--model']
assert sys.argv[sys.argv.index('--sandbox') + 1] == 'read-only'
assert {arg for flag, arg in zip(sys.argv, sys.argv[1:]) if flag == '--disable'} == {
    'apps', 'plugins', 'hooks', 'multi_agent', 'multi_agent_v2', 'shell_tool',
}
assert {arg for flag, arg in zip(sys.argv, sys.argv[1:]) if flag == '-c'} == {
    'approval_policy="never"', 'agents.enabled=false', 'web_search="disabled"', 'model_reasoning_effort="xhigh"',
}
assert {'--ignore-user-config', '--ignore-rules', '--output-schema'} <= set(sys.argv)
assert not ({'GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN'} & os.environ.keys())
assert Path.cwd() != Path(__file__).parent
assert not (Path.cwd() / '.git').exists()
prompt = sys.stdin.read()
assert 'outside.txt' not in prompt and 'independent scope reviewer' in prompt
data = json.loads(prompt.splitlines()[-1])
assert not ({'profile', 'gh_account', 'body', 'title'} & data.keys())
result = {k: data[k] for k in ('candidate_id', 'review_sha256')}
result.update(verdict='approve', reason='Synthetic independent review with bounded data.')
Path(sys.argv[sys.argv.index('--output-last-message') + 1]).write_text(json.dumps(result))
""", encoding="utf-8")
        reviewer.chmod(0o700)
        with patch.dict(os.environ, {key: "synthetic-token-never-forwarded" for key in
                                    ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")}):
            self.assertEqual(self.invoke(codex=str(reviewer))["status"], "approved")
        self.assertEqual(json.loads(self.record("decision").read_bytes())["model"], "test-review-role")

    def test_catalog_revocation_during_broker_approval_link_blocks_apply(self):
        real_link = os.link

        def revoke_before_link(src, dst, *args, **kwargs):
            if dst.endswith(".approval.json"):
                self.catalog_data["entries"] = []
                self.cycle.write_json(self.catalog, self.catalog_data)
            return real_link(src, dst, *args, **kwargs)

        original = self.profile.read_bytes()
        with patch.object(review, "_reviewer", side_effect=self.verdict), patch.object(os, "link", side_effect=revoke_before_link):
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
        self.assertTrue(self.record("approval").exists())
        self.clock += fixtures.cycle.SLOT_SECONDS
        withheld = self.observe()
        self.assertEqual(withheld["status"], "no_scope_candidate")
        self.assertEqual(withheld["scope_exclusions"], {fixtures.SECOND: "no_exact_operator_scope"})
        self.assertEqual(self.profile.read_bytes(), original)
        self.assertTrue(self.record("approval").exists())

    def test_catalog_removal_before_staged_profile_replacement_blocks_apply(self):
        original = self.profile.read_bytes()
        with patch.object(review, "_reviewer", side_effect=self.verdict):
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")

        writer = review.automation._write

        def revoke_during_profile_staging(path, data, *, before_replace=None):
            if path == self.profile:
                self.catalog.unlink()
            return writer(path, data, before_replace=before_replace)

        self.clock += fixtures.cycle.SLOT_SECONDS
        with patch.object(review.automation, "_write", side_effect=revoke_during_profile_staging):
            self.assertEqual(self.observe(), {"status": "blocked", "reason": "review_authority_changed"})
        self.assertEqual(self.profile.read_bytes(), original)

    def test_opted_in_scheduler_requires_independent_broker_decision(self):
        original = self.profile.read_bytes()
        legacy_review = self.cycle.write_review(self.candidate, approved=True)
        legacy_approval = legacy_review.with_name(self.candidate["id"] + ".approval.json")
        self.clock += fixtures.cycle.SLOT_SECONDS
        self.assertEqual(self.observe()["status"], "awaiting_review")
        self.assertEqual(self.profile.read_bytes(), original)
        self.record("review").write_bytes(legacy_review.read_bytes())
        self.record("approval").write_bytes(legacy_approval.read_bytes())
        self.assertEqual(self.observe()["status"], "awaiting_broker_decision")
        self.assertEqual(self.profile.read_bytes(), original)
        self.assertTrue(legacy_approval.is_file())

    def test_profile_change_after_approval_cannot_apply_same_candidate(self):
        with patch.object(review, "_reviewer", side_effect=self.verdict):
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
        prior = {suffix: self.record(suffix) for suffix in ("review", "decision", "approval")}
        before = self.candidate["id"]
        config = json.loads(self.profile.read_bytes())
        config["priority_issue_numbers"].append(999)
        self.cycle.write_json(self.profile, config)
        original = self.profile.read_bytes()
        self.clock += fixtures.cycle.SLOT_SECONDS
        self.assertEqual(self.observe()["status"], "awaiting_review")
        self.assertEqual(self.candidate["id"], before)
        for suffix, old in prior.items():
            self.assertNotEqual(old, self.record(suffix))
            self.record(suffix).write_bytes(old.read_bytes())
        with patch.object(review.promotion, "_check_broker_authority", wraps=review.promotion._check_broker_authority) as check:
            self.assertEqual(self.observe(), {"status": "blocked", "reason": "review_authority_changed"})
        self.assertEqual(check.call_args.args[3]["id"], before)
        self.assertEqual(self.profile.read_bytes(), original)

    def test_unaligned_and_future_decision_slots_do_not_apply(self):
        original = self.profile.read_bytes()
        with patch.object(review, "_reviewer", side_effect=self.verdict):
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
        record = self.record("decision")
        valid = json.loads(record.read_bytes())
        self.clock += fixtures.cycle.SLOT_SECONDS
        for slot in (fixtures.SLOT + 1, fixtures.SLOT + 2 * fixtures.cycle.SLOT_SECONDS):
            with self.subTest(slot=slot):
                self.cycle.write_json(record, dict(valid, slot=slot))
                self.assertEqual(self.observe(), {"status": "blocked", "reason": "review_authority_changed"})
                self.assertEqual(self.profile.read_bytes(), original)

    def test_scope_paths_must_name_existing_regular_files(self):
        for path in ("pipelines/ingestion", "pipelines/ingestion/missing.py"):
            self.entry["paths"] = [path]
            self.cycle.write_json(self.catalog, self.catalog_data)
            with self.subTest(path=path), patch.object(review, "_reviewer") as reviewer:
                self.clock += fixtures.cycle.SLOT_SECONDS
                result = self.observe()
                self.assertEqual(result["status"], "no_scope_candidate")
                self.assertEqual(result["scope_exclusions"], {fixtures.SECOND: "operator_scope_not_supported_at_base"})
                self.assertEqual(self.invoke(codex=sys.executable)["status"], "no_current_candidate")
                reviewer.assert_not_called()
        self.assertEqual(list(self.cycle.inbox.iterdir()), [])

    def test_unavailable_catalog_does_not_prevent_already_scoped_worker(self):
        config = json.loads(self.profile.read_bytes())
        worker = """from pathlib import Path
import sys

prompt, source, path = map(Path, sys.argv[1:])
assert Path.cwd().resolve() != source.resolve()
assert 'UNTRUSTED ISSUE JSON' in prompt.read_text()
assert path.is_file()
path.write_text('ran existing approved work\\n')
"""
        config["coordinator_argv"] = [sys.executable, "-c", worker, "{prompt}", str(self.cycle.source),
                                      fixtures.FIRST_PATH]
        self.cycle.write_json(self.profile, config)
        self.catalog.unlink()
        self.clock += fixtures.cycle.SLOT_SECONDS
        output = io.StringIO()
        with patch.object(review.automation, "GhClient", return_value=self.client), redirect_stdout(output):
            self.assertEqual(review.automation.main(["run", "--config", str(self.profile)]), 0, output.getvalue())
        result = json.loads(output.getvalue())
        self.assertEqual((result["status"], result["issue"]), ("succeeded", fixtures.FIRST))
        self.assertEqual(result["scope_preflight"], {"status": "blocked", "reason": "review_authority_unavailable"})
        self.assertNotIn(str(fixtures.SECOND), json.loads(self.profile.read_bytes())["task_scopes"])

    def test_malformed_catalog_is_an_optional_preflight_failure(self):
        self.catalog.write_bytes(b'{"entries":' + b"[" * 2_000 + b"]" * 2_000 + b"}")
        self.clock += fixtures.cycle.SLOT_SECONDS
        self.assertEqual(self.observe(), {"status": "blocked", "reason": "review_authority_unavailable"})
        normal, _, prepared = review.automation._check_queue(review.automation.load_config(self.profile), self.client)
        self.assertIsNotNone(prepared)
        self.assertEqual((normal["status"], normal["issue"]), ("ready", fixtures.FIRST))

    def test_expiry_before_publication_never_links_approval(self):
        stage = fixtures.cycle._staged_file

        @contextmanager
        def move_time(directory, prefix, payload):
            with stage(directory, prefix, payload) as name:
                if b'"decision":"approved"' in payload:
                    self.clock += fixtures.cycle.SLOT_SECONDS
                yield name

        with patch.object(review, "_reviewer", side_effect=self.verdict), patch.object(fixtures.cycle, "_staged_file", move_time):
            with self.assertRaisesRegex(ValueError, "slot is stale"):
                self.invoke(codex=sys.executable)
        self.assertFalse(self.record("approval").exists())

    def test_base_transition_from_granted_file_to_directory_is_not_dispatchable(self):
        with patch.object(review, "_reviewer", side_effect=self.verdict):
            self.assertEqual(self.invoke(codex=sys.executable)["status"], "approved")
        self.clock += fixtures.cycle.SLOT_SECONDS
        self.assertEqual(self.observe()["status"], "applied")
        target = self.cycle.source / fixtures.SECOND_PATH
        target.unlink()
        target.mkdir()
        (target / "unreviewed.md").write_text("This descendant is outside the approved scope.\n")
        self.cycle.git("add", "-A")
        self.cycle.git("commit", "-qm", "Turn reviewed file into unreviewed directory")
        self.cycle.git("update-ref", fixtures.BASE_REF, "HEAD")
        outcome, _, prepared = review.automation._check_queue(
            review.automation.load_config(self.profile), self.cycle.client(first_open=False))
        self.assertIsNone(prepared)
        self.assertEqual(outcome["pm_exclusions"][fixtures.SECOND], "scope_not_supported_at_base")


if __name__ == "__main__":
    unittest.main()
