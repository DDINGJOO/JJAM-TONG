from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

from threading import Barrier
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "tools" / "agent_workflow.py"
SPEC = importlib.util.spec_from_file_location("agent_workflow", SCRIPT)
workflow = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(workflow)


def task(name, owner="a", state="running", **extra):
    value = {"id": name, "ticket": "#87", "lane": name, "owner": owner, "role": "executor", "scopes": ["owned.txt"], "dependencies": [], "state": state, "acceptance": ["works"], "result": {"state": "complete" if state == "complete" else "unknown"}}
    value.update(extra); return value


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root, self.state = Path(self.tmp.name), Path(self.tmp.name) / "state"
        (self.root / "owned.txt").write_text("before")

    def manifest(self, tasks, revision="r1"):
        return {"run": {"id": "run", "version": "v1", "revision": revision, "source_scope": "owned", "source_root": str(self.root)}, "tasks": tasks}

    def write(self, value):
        path = self.root / "run.json"; path.write_text(json.dumps(value)); return path

    def complete_manifest(self, **extra):
        item = task("one", state="complete", **extra); manifest = self.manifest([item])
        fingerprint = workflow.task_fingerprint(manifest, item)
        validation = {"status":"pass", "command":"python -m unittest", "exit_code":0, "version":"v1", "revision":"r1", "fingerprint":fingerprint, "timestamp":1, "reference":"test"}
        item["validation"] = extra.get("validation", [validation])
        return manifest

    def run_cli(self, *args, cwd=None, stdin=None):
        return subprocess.run([sys.executable, str(SCRIPT), "--state-dir", str(self.state), *args], cwd=cwd or self.root, input=stdin, text=True, capture_output=True, check=False)

    def bind_attempt(self, path, tool="codex", session_id="session"):
        result = self.run_cli("bind", "--manifest", str(path), "--task", "one",
                              "--session-id", session_id, "--tool", tool)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout)["attempt"]

    def stop_hook(self, tool="codex", session_id="session", **fields):
        payload = {"hook_event_name": "Stop", "session_id": session_id, **fields}
        result = self.run_cli("hook", "--tool", tool, stdin=json.dumps(payload))
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)

    def journal_files(self):
        return {path.name: path.read_bytes() for path in (self.state / "journal").glob("*.json")}

    def record_phase(self, attempt, phase, number=1, evidence="ticket-v1"):
        return self.run_cli("record-pdca", "--attempt", attempt, "--phase", phase, "--round", str(number),
                            "--summary", phase + " observation", "--evidence", evidence)

    def reviewer_round(self, manifest, **changes):
        return {
            "reviewer": "reviewer", "persona": "portability", "round": 1,
            "verdict": "approve", "opinion": "Owned input verified", "evidence": "test log",
            "scores": {"correctness": 2, "evidence": 2, "portability": 2, "operations": 1},
            "version": manifest["run"]["version"], "revision": manifest["run"]["revision"],
            "fingerprint": manifest["tasks"][0]["validation"][0]["fingerprint"],
            **changes,
        }

    def test_scope_normalization_and_dependencies_are_enforced(self):
        self.assertTrue(workflow.scope_overlap(["tools/x/../one"], ["tools/one/file"]))
        self.assertFalse(workflow.evaluate(self.manifest([task("one"), task("two", scopes=["owned.txt"])]))["ok"])
        done = task("one", state="complete", validation=[])
        dependent = task("two", state="complete", dependencies=["one"], validation=[])
        self.assertFalse(workflow.evaluate(self.manifest([done, dependent]))["ok"])
        cyclic = []; cyclic.append(cyclic)
        self.assertFalse(workflow.evaluate({"run": self.manifest([])["run"], "tasks": cyclic})["ok"])

    def test_dependency_cycles_and_blank_reasons_are_rejected(self):
        first = task("one", state="complete", dependencies=["two"])
        second = task("two", state="complete", dependencies=["one"])
        manifest = self.manifest([first, second])
        fingerprints = {item["id"]: workflow.task_fingerprint(manifest, item) for item in manifest["tasks"]}
        for item in manifest["tasks"]:
            item["validation"] = [{"status":"pass", "command":"test", "exit_code":0, "version":"v1", "revision":"r1", "fingerprint":fingerprints[item["id"]], "timestamp":1, "reference":"test"}]
        self.assertIn("task dependency cycle", workflow.evaluate(manifest, fingerprints)["message"])
        self.assertIn("task dependency cycle", workflow.evaluate(self.manifest([task("self", dependencies=["self"])]))["message"])
        self.assertFalse(workflow.evaluate(self.manifest([task("wait", state="deferred", reason=" \t ")]))["ok"])

    def test_check_requires_command_and_source_mutation_invalidates_evidence(self):
        manifest = self.complete_manifest(validation=[]); path = self.write(manifest)
        self.assertFalse(workflow.check(path, self.state)["ok"])
        fingerprint = workflow.task_fingerprint(manifest, manifest["tasks"][0])
        manifest["tasks"][0]["validation"] = [{"status":"pass", "command":"python -m unittest", "exit_code":0, "version":"v1", "revision":"r1", "fingerprint":fingerprint, "timestamp":1, "reference":"test"}]
        path = self.write(manifest); self.assertTrue(workflow.check(path, self.state)["ok"])
        (self.root / "owned.txt").write_text("after")
        self.assertFalse(workflow.check(path, self.state)["ok"])

    def test_fingerprint_rejects_symlinked_scope_ancestor(self):
        nested = self.root / "nested"; nested.mkdir()
        (nested / "owned.txt").write_text("content")
        (self.root / "alias").symlink_to(nested, target_is_directory=True)
        manifest = self.manifest([task("one", scopes=["alias/owned.txt"])])
        with self.assertRaisesRegex(ValueError, "owned scope escapes source root"):
            workflow.task_fingerprint(manifest, manifest["tasks"][0])

    def test_qa_requires_current_independent_reviewer_or_coordinator(self):
        manifest = self.complete_manifest(milestone=True, assessments=[])
        fingerprint = workflow.task_fingerprint(manifest, manifest["tasks"][0])
        manifest["tasks"][0]["assessments"] = [{"kind":"human", "status":"pass", "reviewer":"r", "revision":"old", "fingerprint":fingerprint}, {"kind":"agent", "status":"na", "reason":"not applicable", "coordinator":"lead", "revision":"r1", "fingerprint":fingerprint}]
        self.assertFalse(workflow.evaluate(manifest, {"one": fingerprint})["ok"])
        manifest["tasks"][0]["assessments"][0].update({"revision":"r1", "version":"v1"})
        manifest["tasks"][0]["assessments"][1]["version"] = "v1"
        self.assertTrue(workflow.evaluate(manifest, {"one": fingerprint})["ok"])
        manifest["tasks"][0]["assessments"][1]["coordinator"] = "a"
        self.assertFalse(workflow.evaluate(manifest, {"one": fingerprint})["ok"])

    def test_completion_schema_rejects_malformed_identity_acceptance_and_assessors(self):
        manifest = self.complete_manifest()
        fingerprint = workflow.task_fingerprint(manifest, manifest["tasks"][0])
        for field, value in (("id", True), ("version", {}), ("revision", " "), ("source_scope", [])):
            candidate = json.loads(json.dumps(manifest)); candidate["run"][field] = value
            self.assertFalse(workflow.evaluate(candidate, {"one": fingerprint})["ok"], field)
        for acceptance in ("works", [], ["works", " \t "], ["works"] * (workflow.MAX_ACCEPTANCE + 1)):
            candidate = json.loads(json.dumps(manifest)); candidate["tasks"][0]["acceptance"] = acceptance
            self.assertFalse(workflow.evaluate(candidate, {"one": fingerprint})["ok"], repr(acceptance))
        for field, value in (("version", True), ("revision", {}), ("fingerprint", []), ("timestamp", float("nan"))):
            candidate = json.loads(json.dumps(manifest)); candidate["tasks"][0]["validation"][0][field] = value
            self.assertFalse(workflow.evaluate(candidate, {"one": fingerprint})["ok"], field)
        manifest = self.complete_manifest(milestone=True)
        fingerprint = workflow.task_fingerprint(manifest, manifest["tasks"][0])
        manifest["tasks"][0]["assessments"] = [
            {"kind":"human", "status":"pass", "reviewer":True, "version":"v1", "revision":"r1", "fingerprint":fingerprint},
            {"kind":"agent", "status":"pass", "reviewer":"reviewer", "version":"v1", "revision":"r1", "fingerprint":fingerprint},
        ]
        self.assertFalse(workflow.evaluate(manifest, {"one": fingerprint})["ok"])
        manifest["tasks"][0]["assessments"][0]["reviewer"] = "human-reviewer"
        self.assertTrue(workflow.evaluate(manifest, {"one": fingerprint})["ok"])
        manifest["tasks"][0]["assessments"][1]["reviewer"] = {"not": "an identity"}
        self.assertFalse(workflow.evaluate(manifest, {"one": fingerprint})["ok"])

    def test_false_exit_code_and_stale_assessment_version_are_rejected(self):
        manifest = self.complete_manifest()
        fingerprint = workflow.task_fingerprint(manifest, manifest["tasks"][0])
        manifest["tasks"][0]["validation"][0]["exit_code"] = False
        self.assertFalse(workflow.evaluate(manifest, {"one": fingerprint})["ok"])
        manifest = self.complete_manifest(milestone=True)
        fingerprint = workflow.task_fingerprint(manifest, manifest["tasks"][0])
        manifest["tasks"][0]["assessments"] = [
            {"kind":"human", "status":"pass", "reviewer":"r", "version":"old", "revision":"r1", "fingerprint":fingerprint},
            {"kind":"agent", "status":"pass", "reviewer":"r2", "version":"v1", "revision":"r1", "fingerprint":fingerprint},
        ]
        self.assertFalse(workflow.evaluate(manifest, {"one": fingerprint})["ok"])

    def test_real_hook_events_bind_and_stop_for_both_tools_from_subdir(self):
        manifest = self.complete_manifest(); path = self.write(manifest)
        for tool in ("codex", "claude"):
            bound = self.run_cli("bind", "--manifest", str(path), "--task", "one", "--session-id", "s", "--tool", tool)
            self.assertEqual(0, bound.returncode, bound.stderr)
        subdir = self.root / "nested"; subdir.mkdir()
        for tool in ("codex", "claude"):
            start = self.run_cli("hook", "--tool", tool, cwd=subdir, stdin=json.dumps({"hook_event_name":"SessionStart", "session_id":"s"}))
            self.assertEqual(0, start.returncode); self.assertIn("bound", json.loads(start.stdout)["hookSpecificOutput"]["additionalContext"])
            stopped = self.run_cli("hook", "--tool", tool, cwd=subdir, stdin=json.dumps({"hook_event_name":"Stop", "session_id":"s", "stop_hook_active":False}))
            self.assertEqual({}, json.loads(stopped.stdout))
            child = self.run_cli("hook", "--tool", tool, cwd=subdir, stdin=json.dumps({"hook_event_name":"SubagentStop", "session_id":"s", "agent_id":"child-1", "agent_type":"executor", "stop_hook_active":False}))
            self.assertEqual({}, json.loads(child.stdout))
            for event in ("Stop", "SubagentStop"):
                loop_payload = {"hook_event_name":event, "session_id":"s", "stop_hook_active":True}
                if event == "SubagentStop": loop_payload.update({"agent_id":"child-1", "agent_type":"executor"})
                loop = self.run_cli("hook", "--tool", tool, cwd=subdir, stdin=json.dumps(loop_payload))
                self.assertEqual({}, json.loads(loop.stdout))

    def test_real_stop_blocks_incomplete_but_deferred_stops_with_pending_work(self):
        incomplete = self.write(self.manifest([task("one")]))
        self.assertEqual(0, self.run_cli("bind", "--manifest", str(incomplete), "--task", "one", "--session-id", "open", "--tool", "codex").returncode)
        blocked = self.run_cli("hook", "--tool", "codex", stdin=json.dumps({"hook_event_name":"Stop", "session_id":"open", "stop_hook_active":False}))
        self.assertEqual(0, blocked.returncode); self.assertEqual("block", json.loads(blocked.stdout)["decision"])
        for tool in ("codex", "claude"):
            child = self.run_cli("hook", "--tool", tool, stdin=json.dumps({"hook_event_name":"SubagentStop", "session_id":"open", "agent_id":"child-1", "agent_type":"executor", "stop_hook_active":False}))
            self.assertEqual(0, child.returncode); self.assertEqual({}, json.loads(child.stdout))
        deferred = self.write(self.manifest([task("two", state="deferred", reason="await dependency")]))
        self.assertEqual(0, self.run_cli("bind", "--manifest", str(deferred), "--task", "two", "--session-id", "deferred", "--tool", "claude").returncode)
        allowed = self.run_cli("hook", "--tool", "claude", stdin=json.dumps({"hook_event_name":"Stop", "session_id":"deferred", "stop_hook_active":False}))
        self.assertEqual({}, json.loads(allowed.stdout))
        status = self.run_cli("status")
        self.assertEqual("deferred", json.loads(status.stdout)["pending"][0]["state"])

    def test_unbound_advisory_malformed_state_and_input_are_bounded(self):
        advisory = self.run_cli("hook", "--tool", "codex", stdin=json.dumps({"hook_event_name":"UserPromptSubmit", "session_id":"none"}))
        self.assertEqual(0, advisory.returncode); self.assertIn("advisory", advisory.stdout)
        self.state.mkdir(); (self.state / "state.json").write_text("{")
        status = self.run_cli("status")
        self.assertNotEqual(0, status.returncode); self.assertIn("workflow state invalid", status.stdout)
        loop = self.run_cli("hook", "--tool", "codex", stdin=json.dumps({"hook_event_name":"Stop", "session_id":"s", "stop_hook_active":True}))
        self.assertEqual(0, loop.returncode); self.assertEqual({}, json.loads(loop.stdout))
        bad = self.run_cli("hook", "--tool", "codex", stdin="x" * (workflow.MAX_INPUT + 1))
        self.assertEqual(0, bad.returncode); self.assertLessEqual(len(bad.stdout), 600); self.assertNotIn("x" * 20, bad.stdout)

    def test_corrupt_state_and_broken_bound_manifest_have_distinct_stop_decisions(self):
        manifest = self.complete_manifest(); path = self.write(manifest)
        for tool in ("codex", "claude"):
            self.assertEqual(0, self.run_cli("bind", "--manifest", str(path), "--task", "one", "--session-id", "bound", "--tool", tool).returncode)
        path.write_text("{")
        for tool in ("codex", "claude"):
            broken = self.run_cli("hook", "--tool", tool, stdin=json.dumps({"hook_event_name":"Stop", "session_id":"bound", "stop_hook_active":False}))
            self.assertEqual(0, broken.returncode); self.assertEqual("block", json.loads(broken.stdout)["decision"])
            self.assertEqual("bound task manifest unavailable", json.loads(broken.stdout)["reason"])
        (self.state / "state.json").write_text("{")
        for tool in ("codex", "claude"):
            stopped = self.run_cli("hook", "--tool", tool, stdin=json.dumps({"hook_event_name":"Stop", "session_id":"bound", "stop_hook_active":False}))
            child = self.run_cli("hook", "--tool", tool, stdin=json.dumps({"hook_event_name":"SubagentStop", "session_id":"bound", "agent_id":"child-1", "agent_type":"executor", "stop_hook_active":False}))
            self.assertEqual(0, stopped.returncode); self.assertEqual({}, json.loads(stopped.stdout))
            self.assertEqual(0, child.returncode); self.assertEqual({}, json.loads(child.stdout))

    def test_same_session_id_is_isolated_by_tool(self):
        incomplete = self.write(self.manifest([task("one")]))
        bound = self.run_cli("bind", "--manifest", str(incomplete), "--task", "one", "--session-id", "shared", "--tool", "codex")
        self.assertEqual(0, bound.returncode, bound.stderr)
        codex = self.run_cli("hook", "--tool", "codex", stdin=json.dumps({"hook_event_name":"Stop", "session_id":"shared", "stop_hook_active":False}))
        claude = self.run_cli("hook", "--tool", "claude", stdin=json.dumps({"hook_event_name":"Stop", "session_id":"shared", "stop_hook_active":False}))
        self.assertEqual("block", json.loads(codex.stdout)["decision"])
        self.assertEqual({}, json.loads(claude.stdout))

    def test_duplicate_stops_preserve_start_and_finish_for_both_tools(self):
        for tool in ("codex", "claude"):
            with self.subTest(tool=tool):
                manifest = self.complete_manifest()
                path = self.write(manifest)
                attempt = self.bind_attempt(path, tool)
                start_name, finish_name = f"{attempt}.start.json", f"{attempt}.finish.json"
                before_stop = self.journal_files()
                self.assertNotIn(finish_name, before_stop)
                self.assertEqual({}, self.stop_hook(tool, stop_hook_active=True))
                self.assertEqual(before_stop, self.journal_files())

                self.assertEqual({}, self.stop_hook(tool))
                first_stop = self.journal_files()
                self.assertEqual(before_stop[start_name], first_stop[start_name])
                start = json.loads(first_stop[start_name])
                finish = json.loads(first_stop[finish_name])
                self.assertEqual(attempt, start["attempt"])
                self.assertEqual(attempt, finish["attempt"])
                self.assertEqual(tool, start["tool"])
                self.assertEqual("complete", finish["state"])
                self.assertEqual(["test"], finish["validation_references"])

                manifest["tasks"][0]["validation"][0]["reference"] = "later evidence"
                self.write(manifest)
                self.assertEqual({}, self.stop_hook(tool))
                self.assertEqual(first_stop, self.journal_files())

    def test_attempts_are_isolated_by_tool_and_run_and_unbound_stops_do_not_capture(self):
        manifest = self.complete_manifest()
        path = self.write(manifest)
        for tool in ("codex", "claude"):
            self.assertEqual({}, self.stop_hook(tool))
        self.assertEqual({}, self.journal_files())

        codex_first = self.bind_attempt(path)
        self.assertEqual({}, self.stop_hook("claude"))
        self.assertEqual({f"{codex_first}.start.json"}, set(self.journal_files()))
        claude_first = self.bind_attempt(path, "claude")
        self.assertEqual({}, self.stop_hook("codex"))
        self.assertNotIn(f"{claude_first}.finish.json", self.journal_files())
        self.assertEqual({}, self.stop_hook("claude"))
        first_run = self.journal_files()

        manifest["run"]["id"] = "another-run"
        self.write(manifest)
        codex_next = self.bind_attempt(path)
        self.assertEqual({}, self.stop_hook())
        self.assertEqual({}, self.stop_hook(session_id="unbound"))

        identities = {codex_first: ("codex", "run"), claude_first: ("claude", "run"),
                      codex_next: ("codex", "another-run")}
        self.assertEqual(3, len(identities))
        files = self.journal_files()
        self.assertEqual({f"{attempt}.{phase}.json" for attempt in identities
                          for phase in ("start", "finish")}, set(files))
        self.assertEqual(first_run, {name: files[name] for name in first_run})
        for attempt, identity in identities.items():
            start = json.loads(files[f"{attempt}.start.json"])
            self.assertEqual(identity, (start["tool"], start["run_id"]))

    def test_blocked_or_stale_scorecard_does_not_finish_bound_attempt(self):
        manifest = self.complete_manifest()
        path = self.write(manifest)
        attempt = self.bind_attempt(path)
        start_only = self.journal_files()
        self.assertEqual({f"{attempt}.start.json"}, set(start_only))
        for changes in ({"verdict": "blocked"}, {"verdict": "comment"}, {"version": "older-version"},
                        {"revision": "older-revision"}, {"fingerprint": "0" * 64}):
            with self.subTest(changes=changes):
                manifest["tasks"][0]["review_rounds"] = [self.reviewer_round(manifest, **changes)]
                self.write(manifest)
                checked = self.run_cli("check", "--manifest", str(path))
                self.assertNotEqual(0, checked.returncode)
                self.assertIn("review approval missing or stale", json.loads(checked.stdout)["message"])
                self.assertEqual("block", self.stop_hook()["decision"])
                self.assertEqual(start_only, self.journal_files())

    def test_author_response_and_next_round_for_same_persona_are_recorded(self):
        manifest = self.complete_manifest()
        first = self.reviewer_round(manifest, verdict="changes_requested", opinion="Show update coverage")
        manifest["tasks"][0]["review_rounds"] = [first]
        path = self.write(manifest)
        attempt = self.bind_attempt(path, "claude")
        self.assertEqual("block", self.stop_hook("claude")["decision"])

        (self.root / "owned.txt").write_text("revised input")
        manifest = self.complete_manifest()
        first["author_response"] = {
            "actor": "a", "summary": "Added coverage for the updated input", "evidence": "test log",
            "version": "v1", "revision": "r1", "fingerprint": manifest["tasks"][0]["validation"][0]["fingerprint"],
        }
        manifest["tasks"][0]["review_rounds"] = [first]
        self.write(manifest)
        self.assertEqual("block", self.stop_hook("claude")["decision"])
        self.assertNotIn(f"{attempt}.finish.json", self.journal_files())

        second = self.reviewer_round(manifest, round=2, opinion="Update coverage verified",
                                     evidence="updated test log")
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        manifest["tasks"][0]["review_rounds"].append(second)
        self.write(manifest)
        self.assertEqual({}, self.stop_hook("claude"))
        finish = json.loads(self.journal_files()[f"{attempt}.finish.json"])
        self.assertEqual([first, second], finish["review_rounds"])

    def test_completed_stop_cannot_rewrite_an_explicitly_blocked_attempt(self):
        path = self.write(self.manifest([task("one", state="blocked", reason="waiting for input")]))
        attempt = self.bind_attempt(path)
        self.assertEqual({}, self.stop_hook())
        self.write(self.complete_manifest())
        self.assertEqual("terminal outcome changed; bind a new run", self.stop_hook()["reason"])
        self.assertEqual("blocked", json.loads(self.journal_files()[f"{attempt}.finish.json"])["state"])

    def test_concurrent_conflicting_finishes_accept_only_the_persisted_outcome(self):
        manifest = self.complete_manifest()
        path = self.write(manifest)
        attempt = self.bind_attempt(path)
        completed = manifest["tasks"][0]
        blocked = {**completed, "state": "blocked", "reason": "waiting for input"}
        binding = {"attempt": attempt}
        fingerprint = completed["validation"][0]["fingerprint"]
        barrier = Barrier(2)
        write = workflow.journal_once

        def simultaneous_write(path, value):
            barrier.wait(timeout=5)
            return write(path, value)

        def finish(item):
            try:
                workflow.finish_attempt(self.state, binding, manifest, item, fingerprint)
                return item["state"]
            except ValueError as error:
                return str(error)

        with patch.object(workflow, "journal_once", simultaneous_write), ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(finish, [completed, blocked]))
        stored = json.loads(self.journal_files()[f"{attempt}.finish.json"])
        self.assertCountEqual([stored["state"], "terminal outcome changed; bind a new run"], outcomes)

    def test_bound_author_cannot_be_replaced_and_approve_the_same_attempt(self):
        manifest = self.complete_manifest()
        path = self.write(manifest)
        attempt = self.bind_attempt(path)
        manifest["tasks"][0]["owner"] = "another-author"
        manifest["tasks"][0]["review_rounds"] = [self.reviewer_round(manifest, reviewer="a")]
        self.write(manifest)
        self.assertEqual("binding no longer matches run or ticket", self.stop_hook()["reason"])
        self.assertNotIn(f"{attempt}.finish.json", self.journal_files())

    def test_journal_tracks_created_and_changed_adrs_in_owned_scopes(self):
        existing = "docs/decisions/0042-retention.md"
        created = "docs/decisions/0067-replay.md"
        unrelated = "docs/decisions/0091-unrelated.md"
        (self.root / "docs/decisions").mkdir(parents=True)
        (self.root / existing).write_bytes(b"initial decision")
        (self.root / unrelated).write_bytes(b"another task's decision")
        scopes = ["owned.txt", existing, created]
        path = self.write(self.manifest([task("one", scopes=scopes)]))
        attempt = self.bind_attempt(path)
        start = json.loads(self.journal_files()[f"{attempt}.start.json"])
        initial_hash = sha256(b"initial decision").hexdigest()
        self.assertEqual({existing: initial_hash}, start["adr_before"])

        (self.root / existing).write_bytes(b"updated decision")
        (self.root / created).write_bytes(b"new decision")
        (self.root / unrelated).write_bytes(b"another task's updated decision")
        self.write(self.complete_manifest(scopes=scopes, related_adrs=[created, existing]))
        self.assertEqual({}, self.stop_hook())
        finish = json.loads(self.journal_files()[f"{attempt}.finish.json"])
        self.assertEqual([existing, created], finish["related_adrs"])
        self.assertEqual([
            {"path": existing, "before": initial_hash, "after": sha256(b"updated decision").hexdigest()},
            {"path": created, "before": None, "after": sha256(b"new decision").hexdigest()},
        ], finish["adr_changes"])

    def test_assigned_review_panel_cannot_be_cleared_to_finish(self):
        manifest = self.complete_manifest(required_personas=["platform", "sre"])
        path = self.write(manifest)
        attempt = self.bind_attempt(path)
        self.assertEqual("block", self.stop_hook()["decision"])
        manifest["tasks"][0].pop("required_personas")
        self.write(manifest)
        self.assertEqual("block", self.stop_hook()["decision"])
        self.assertNotIn(f"{attempt}.finish.json", self.journal_files())

    def test_journal_preserves_process_and_lessons_without_copying_hook_text(self):
        checkpoint = {"kind": "hypothesis", "actor": "author", "summary": "Cache refresh may be stale",
                      "evidence": "probe note", "at": "2026-12-09T12:30:00Z"}
        lesson = {"kind": "intent_mismatch", "pattern": "Assert fixture text only",
                  "impact": "False positive on behavior", "correction": "Run behavior against a changed input",
                  "verification": "Remove the fix and assert the test fails", "evidence": "review round 1"}
        path = self.write(self.complete_manifest(checkpoints=[checkpoint], lessons=[lesson]))
        attempt = self.bind_attempt(path)
        payload = {"hook_event_name": "Stop", "session_id": "session", "last_assistant_message": "unrelated transcript"}
        self.assertEqual({}, json.loads(self.run_cli("hook", "--tool", "codex", stdin=json.dumps(payload)).stdout))
        receipt = self.run_cli("journal", "--attempt", attempt)
        self.assertEqual(0, receipt.returncode, receipt.stderr)
        self.assertNotIn(payload["last_assistant_message"], receipt.stdout)
        finish = json.loads(receipt.stdout)["finish"]
        self.assertEqual([checkpoint], finish["checkpoints"])
        self.assertEqual([lesson], finish["lessons"])

    def test_pdca_persists_before_stop_and_allows_only_identical_replays(self):
        path = self.write(self.manifest([task("one", pdca_required=True)]))
        attempt = self.bind_attempt(path, "claude")
        self.assertNotEqual(0, self.record_phase(attempt, "do").returncode)
        first = self.record_phase(attempt, "plan")
        duplicate = self.record_phase(attempt, "plan")
        self.assertEqual(0, first.returncode)
        self.assertEqual(first.stdout, duplicate.stdout)
        self.assertNotEqual(0, self.record_phase(attempt, "plan", evidence="different").returncode)
        self.assertEqual(0, self.record_phase(attempt, "do").returncode)
        journal = json.loads(self.run_cli("journal", "--attempt", attempt).stdout)
        self.assertIsNone(journal["finish"])
        self.assertEqual(["plan", "do"], [item["phase"] for item in journal["pdca"]])
        self.assertEqual({"a"}, {item["actor"] for item in journal["pdca"]})

    def test_latest_pdca_round_must_close_before_completed_stop(self):
        path = self.write(self.complete_manifest(pdca_required=True))
        attempt = self.bind_attempt(path)
        self.assertIn("Plan, Do, Check, Act", self.stop_hook()["reason"])
        for phase in workflow.PDCA_PHASES:
            self.assertEqual(0, self.record_phase(attempt, phase).returncode)
        self.assertEqual(0, self.record_phase(attempt, "plan", number=2).returncode)
        self.assertIn("Plan, Do, Check, Act", self.stop_hook()["reason"])
        for phase in ("do", "check", "act"):
            self.assertEqual(0, self.record_phase(attempt, phase, number=2).returncode)
        closed = self.run_cli("finish", "--attempt", attempt)
        self.assertEqual(0, closed.returncode, closed.stdout)
        self.assertEqual({}, self.stop_hook())
        journal = json.loads(self.run_cli("journal", "--attempt", attempt).stdout)
        self.assertEqual("complete", journal["finish"]["state"])
        self.assertEqual([1] * 4 + [2] * 4, [item["round"] for item in journal["pdca"]])
        self.assertNotEqual(0, self.record_phase(attempt, "plan", number=3).returncode)

    def test_deferred_stop_keeps_partial_pdca_for_its_owner(self):
        path = self.write(self.manifest([task("one", owner="infra-agent", state="deferred",
                                             reason="waiting for test inputs", pdca_required=True)]))
        attempt = self.bind_attempt(path)
        self.assertEqual(0, self.record_phase(attempt, "plan").returncode)
        self.assertEqual({}, self.stop_hook())
        journal = json.loads(self.run_cli("journal", "--attempt", attempt).stdout)
        self.assertEqual("deferred", journal["finish"]["state"])
        self.assertEqual("infra-agent", journal["pdca"][0]["actor"])
        self.assertNotEqual(0, self.record_phase(attempt, "do").returncode)

    def test_completion_cannot_erase_bound_pdca_requirement(self):
        path = self.write(self.complete_manifest(pdca_required=True))
        attempt = self.bind_attempt(path)
        self.write(self.complete_manifest())
        self.assertIn("PDCA requirement changed", self.stop_hook()["reason"])
        self.assertNotIn(f"{attempt}.finish.json", self.journal_files())

    def test_malformed_manifest_field_types_return_structured_failures(self):
        path = self.write({"run": [], "tasks": [{"id":"one", "result": []}]})
        result = self.run_cli("check", "--manifest", str(path))
        self.assertNotEqual(0, result.returncode); self.assertEqual(False, json.loads(result.stdout)["ok"])
        path = self.write({"run": self.manifest([])["run"], "tasks": {"not":"a list"}})
        result = self.run_cli("fingerprint", "--manifest", str(path), "--task", "one")
        self.assertNotEqual(0, result.returncode); self.assertEqual(False, json.loads(result.stdout)["ok"])

    def test_enum_errors_neither_bind_nor_pass_stop_for_an_existing_binding(self):
        manifest = self.complete_manifest(milestone=True)
        item = manifest["tasks"][0]
        identity = {"version": "v1", "revision": "r1", "fingerprint": workflow.task_fingerprint(manifest, item)}
        item["assessments"] = [dict(identity, kind=kind, status="pass", reviewer="independent")
                               for kind in ("human", "agent")]
        path = self.write(manifest)
        for tool in ("codex", "claude"):
            bound = self.run_cli("bind", "--manifest", str(path), "--task", "one", "--session-id", "bound", "--tool", tool)
            self.assertEqual(0, bound.returncode, bound.stderr)

        for fields, value in (
            (("state",), []),
            (("state",), "invented"),
            (("result", "state"), {}),
            (("result", "state"), False),
            (("validation", 0, "status"), []),
            (("assessments", 0, "kind"), {}),
            (("assessments", 0, "kind"), "api"),
            (("assessments", 1, "status"), None),
        ):
            with self.subTest(fields=fields, value=value):
                malformed = json.loads(json.dumps(manifest))
                container = malformed["tasks"][0]
                for field in fields[:-1]:
                    container = container[field]
                container[fields[-1]] = value
                self.write(malformed)

                before = (self.state / "state.json").read_bytes()
                rejected = self.run_cli("bind", "--manifest", str(path), "--task", "one", "--session-id", "new", "--tool", "codex")
                self.assertEqual((rejected.returncode, rejected.stderr), (1, ""))
                self.assertFalse(json.loads(rejected.stdout)["ok"])
                self.assertEqual((self.state / "state.json").read_bytes(), before)

                checked = self.run_cli("check", "--manifest", str(path))
                self.assertEqual((checked.returncode, checked.stderr), (1, ""))
                self.assertFalse(json.loads(checked.stdout)["ok"])
                for tool in ("codex", "claude"):
                    stopped = self.run_cli("hook", "--tool", tool, stdin=json.dumps({"hook_event_name": "Stop", "session_id": "bound", "stop_hook_active": False}))
                    self.assertEqual((stopped.returncode, stopped.stderr), (0, ""))
                    self.assertEqual(json.loads(stopped.stdout), {"decision": "block", "reason": "bound task incomplete"})

    def test_stop_checks_the_same_manifest_snapshot_it_uses_for_its_decision(self):
        running = self.manifest([task("one")])
        path = self.write(running)
        bound = self.run_cli("bind", "--manifest", str(path), "--task", "one", "--session-id", "bound", "--tool", "codex")
        self.assertEqual(0, bound.returncode, bound.stderr)
        original_load = workflow.load_json
        event = json.dumps({"hook_event_name": "Stop", "session_id": "bound", "stop_hook_active": False}).encode()

        replacements = {"unvalidated completion": self.manifest([task("one", state="complete")]),
                        "malformed task list": {"tasks": None}}
        for change, replacement in replacements.items():
            with self.subTest(change=change):
                self.write(running)
                manifest_reads = []

                def load_then_replace(candidate, label="manifest"):
                    value = original_load(candidate, label)
                    if Path(candidate).resolve() == path.resolve():
                        manifest_reads.append(candidate)
                        path.write_text(json.dumps(replacement))
                    return value

                with io.TextIOWrapper(io.BytesIO(event)) as stdin, patch.object(workflow.sys, "stdin", stdin), \
                        patch.object(workflow, "load_json", side_effect=load_then_replace):
                    result = workflow.hook(SimpleNamespace(tool="codex", state_dir=self.state))
                self.assertEqual(workflow.hook_wire("Stop", result), {"decision": "block", "reason": "bound task incomplete"})
                self.assertEqual(len(manifest_reads), 1)


if __name__ == "__main__": unittest.main()
