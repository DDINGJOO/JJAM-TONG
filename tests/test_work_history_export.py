import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "work_history_export.py"
SOURCE = "84a43e96-8057-4efa-8ffa-f7743e2f97a0"
ISSUE = "https://github.com/DDINGJOO/JJAM-TONG/issues/205"
STARTED = "2026-12-09T12:00:00+00:00"
FINISHED = "2026-12-09T13:00:00Z"
ATTEMPT = "c" * 64
OTHER = "a" * 64


def text_property(*values):
    return [{"type": "text", "text": {"content": value}} for value in values]


class WorkHistoryExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.journal = self.root / "journal"
        self.journal.mkdir()

    def write(self, kind, attempt=ATTEMPT, **fields):
        path = self.journal / f"{attempt}.{kind}.json"
        record = {"schema": 1, "attempt": attempt, **fields}
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def start(self, attempt=ATTEMPT, **fields):
        record = {"ticket": "#205", "task_id": "proposal", "owner": "writer", "started_at": STARTED,
                  "tool": "codex", "run_id": "run1", "role": "executor", **fields}
        return self.write("start", attempt, **record)

    def run_cli(self, *attempts, source=SOURCE):
        command = [sys.executable, str(SCRIPT), "--state-dir", str(self.root)]
        if source is not None:
            command.extend(["--data-source-id", source])
        for attempt in attempts:
            command.extend(["--attempt", attempt])
        return subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=5)

    def proposal(self, *attempts):
        process = self.run_cli(*attempts)
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(process.stdout)

    def assert_rejected(self, process, message):
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(process.stdout, "")
        self.assertIn(message, process.stderr)

    def test_complete_row_uses_notion_shapes_and_preserves_review_history(self):
        self.start(required_personas=["portability"], parent_ticket="#93")
        version = {"version": "v1", "revision": "r2", "fingerprint": "f" * 64}
        scores = {"correctness": 2, "evidence": 1, "portability": 2, "operations": None}
        opinion = "Finding\n```\n<mention-user url=\"https://example.com/user\"/>\n[open](https://example.com)"
        review = {"reviewer": "peer", "persona": "portability", "round": 1, "verdict": "changes_requested",
                  "scores": scores, "opinion": opinion, "evidence": "Negative case", **version,
                  "scope_note": "No infrastructure changes in this review",
                  "author_response": {"actor": "writer", "summary": "Added a counterexample", "evidence": "Test result",
                                      **version}}
        checkpoint = {"kind": "hypothesis", "actor": "writer", "summary": "Check alternate input", "evidence": "Repro"}
        lesson = {"kind": "incorrect", "pattern": "Only happy path", "impact": "Missed failure",
                  "correction": "Exercise counterexample", "verification": "Suite passed", "evidence": "Round 2"}
        adr = "docs/decisions/0017-work-history-and-review.md"
        comment = ISSUE + "#issuecomment-123"
        self.write("finish", finished_at=FINISHED, state="complete", result="complete",
                   review_rounds=[review, {**review, "round": 2, "verdict": "approve", "opinion": "Verified"}],
                   checkpoints=[checkpoint], lessons=[lesson], related_adrs=[adr],
                   adr_changes=[{"path": adr, "before": None, "after": "d" * 64}],
                   validation_references=["Local suite"], evidence_comment_url=comment,
                   next_actions=["Check approval", "Apply approved rows"], **version)
        self.write("pdca", entries=[{"phase": phase, "round": 1, "actor": "writer", "at": STARTED,
                                     "summary": f"{phase} summary", "evidence": f"{phase} evidence"}
                                    for phase in ("plan", "do", "check", "act")])
        before = {path.name: path.read_bytes() for path in self.journal.iterdir()}

        proposal = self.proposal(ATTEMPT)

        self.assertEqual(before, {path.name: path.read_bytes() for path in self.journal.iterdir()})
        self.assertTrue(proposal["dry_run"])
        self.assertTrue(proposal["requires_review"])
        self.assertEqual(proposal["target"], {"name": "JJAM-TONG 작업 이력", "data_source_id": SOURCE})
        row, = proposal["rows"]
        self.assertEqual(set(row), {"properties", "markdown"})
        self.assertEqual(row["properties"], {
            "작업명": {"title": text_property("#205 · proposal")},
            "실행 키": {"rich_text": text_property(f"jjamtong:attempt:{ATTEMPT}")},
            "시작 시각": {"date": {"start": STARTED}}, "종료 시각": {"date": {"start": FINISHED}},
            "결과": {"select": {"name": "검토 통과"}}, "이슈": {"url": ISSUE}, "근거 댓글": {"url": comment},
            "다음 조치": {"rich_text": text_property("Check approval\nApply approved rows")},
        })
        markdown = row["markdown"]
        for value in ("parent_ticket: #93", "state: complete", "result: complete", "## PDCA", "phase: act",
                      "## 체크포인트", "Check alternate input", "## 검토 라운드", "verdict: changes_requested",
                      "### 점수", "correctness: 2", "operations: 해당 없음", "### 작성자 답변",
                      "Added a counterexample", "verdict: approve",
                      "Local suite", "## ADR", adr, "## 교훈", "Missed failure", "## 다음 조치", "Apply approved rows"):
            self.assertIn(value, markdown)
        self.assertIn("opinion: Finding\n  | ```\n  | <mention-user", markdown)
        outside = "\n".join(markdown.split("\n```\n")[::2])
        self.assertNotIn("https://example.com", outside)
        self.assertNotIn("<mention-user", outside)

    def test_unfinished_rows_are_sorted_deduplicated_and_keep_unknowns(self):
        self.start(ticket=ISSUE, started_at=None)
        self.start(OTHER, task_id="no-progress")
        self.write("pdca", entries=[{"phase": "plan", "round": 1, "actor": "writer", "at": None,
                                     "summary": "Plan only", "evidence": "Local note"}])
        first = self.run_cli(ATTEMPT, OTHER, ATTEMPT)
        second = self.run_cli(OTHER, ATTEMPT)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        no_progress, planned = json.loads(first.stdout)["rows"]
        self.assertEqual(no_progress["properties"]["실행 키"]["rich_text"], text_property(f"jjamtong:attempt:{OTHER}"))
        self.assertNotIn("## PDCA", no_progress["markdown"])
        self.assertEqual(planned["properties"]["이슈"], {"url": ISSUE})
        self.assertEqual(planned["properties"]["결과"], {"select": {"name": "진행 중"}})
        for key in ("시작 시각", "종료 시각", "근거 댓글", "다음 조치"):
            self.assertNotIn(key, planned["properties"])
        for value in ("Plan only", "at: 미확인", "parent_ticket: 미확인", "finished_at: 종료 기록 없음",
                      "state: 미확인", "result: 미확인"):
            self.assertIn(value, planned["markdown"])

    def test_review_summary_does_not_replace_recorded_terminal_state(self):
        self.start()
        for state, category, review in (
                ("block_awaiting_authority", "실행 종료", []),
                ("complete", "실행 종료", [{"reviewer": "peer", "persona": "qa", "round": 1, "verdict": "approve"}]),
                ("blocked", "후속 수정", [{"reviewer": "peer", "persona": "qa", "round": 1, "verdict": "changes_requested"}]),
                ("timed_out", "시간 초과", []), ("failed", "실행 실패", [])):
            with self.subTest(state=state):
                self.write("finish", state=state, result="unknown", finished_at="local time", review_rounds=review)
                row, = self.proposal(ATTEMPT)["rows"]
                self.assertEqual(row["properties"]["결과"]["select"]["name"], category)
                self.assertNotIn("종료 시각", row["properties"])
                self.assertIn(f"state: {state}\nresult: unknown", row["markdown"])
                self.assertIn("finished_at: 미확인", row["markdown"])

    def test_never_guesses_links_from_paths_or_unvetted_urls(self):
        for ticket in ("205", "docs/issues/205", ISSUE + "?q=public", ISSUE + "#issuecomment-9",
                       ISSUE.replace("DDINGJOO", "other"), ISSUE.replace("github.com", "github.com.evil.example"),
                       "#２０５"):
            with self.subTest(ticket=ticket):
                self.start(ticket=ticket)
                self.write("finish", evidence_comment_url=ISSUE + "#issuecomment-7?z=8",
                           validation_references=[ISSUE + "#issuecomment-7"])
                row, = self.proposal(ATTEMPT)["rows"]
                self.assertEqual(row["properties"]["작업명"]["title"], text_property(f"{ticket} · proposal"))
                self.assertNotIn("이슈", row["properties"])
                self.assertNotIn("근거 댓글", row["properties"])

    def test_version_matched_approval_requires_a_valid_scorecard(self):
        self.start(required_personas=["qa"])
        version = {"version": "v2", "revision": "commit2", "fingerprint": "f" * 64}
        record = {"reviewer": "peer", "persona": "qa", "round": 1, "verdict": "approve",
                  "opinion": "Checked", "evidence": "reproduction", **version}
        for extra in ({}, {"scores": {"correctness": 0, "evidence": 2, "portability": 2, "operations": 2}}):
            with self.subTest(extra=extra):
                self.write("finish", state="complete", result="complete", finished_at=FINISHED,
                           review_rounds=[{**record, **extra}], **version)
                row, = self.proposal(ATTEMPT)["rows"]
                self.assertEqual(row["properties"]["결과"], {"select": {"name": "실행 종료"}})
                self.assertIn("verdict: approve", row["markdown"])

    def test_invalid_attempts_and_record_identities_fail_the_batch(self):
        self.start()
        self.assert_rejected(self.run_cli(ATTEMPT, "../state"), "lowercase SHA-256")
        self.assert_rejected(self.run_cli(ATTEMPT, "f" * 64), "missing journal record")
        self.assert_rejected(self.run_cli(ATTEMPT, source=None), "--data-source-id")
        self.assert_rejected(self.run_cli(ATTEMPT, source="wrong"), "must be a UUID")
        for kind in ("start", "finish", "pdca"):
            with self.subTest(kind=kind):
                path = self.write(kind)
                for value in ({"schema": 1, "attempt": OTHER}, {"schema": True, "attempt": ATTEMPT}):
                    path.write_text(json.dumps(value), encoding="utf-8")
                    self.assert_rejected(self.run_cli(ATTEMPT), "schema or attempt identity")
                path.unlink()
                self.start()
        self.write("finish", ticket="#206")
        self.assert_rejected(self.run_cli(ATTEMPT), "invalid task identity")

    def test_reads_only_regular_bounded_files_under_the_journal(self):
        start = self.start()
        finish = start.with_name(f"{ATTEMPT}.finish.json")
        outside = self.root / "finish.json"
        outside.write_bytes(start.read_bytes())
        finish.symlink_to(outside)
        self.assert_rejected(self.run_cli(ATTEMPT), "cannot open journal record")
        finish.unlink()
        os.mkfifo(finish)
        self.assert_rejected(self.run_cli(ATTEMPT), "must be a regular file")
        finish.unlink()
        finish.write_bytes(b" " * (1024 * 1024 + 1))
        self.assert_rejected(self.run_cli(ATTEMPT), "record exceeds size limit")
        elsewhere = self.journal.rename(self.root / "elsewhere")
        self.journal.symlink_to(elsewhere, target_is_directory=True)
        self.assert_rejected(self.run_cli(ATTEMPT), "cannot open the local journal directory")


if __name__ == "__main__":
    unittest.main()
