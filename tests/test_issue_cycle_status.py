"""A release and its saved notes do not assert that the tests passed."""

from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import issue_cycle_status as cycle


class CycleStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve() / "different layout"
        (self.state / "runs").mkdir(parents=True)
        (self.state / "claims").mkdir()
        self.token = "1a" * 16
        self.active = self.state / "active.json"
        self.claim = self.state / "claims" / (self.token + ".json")
        self.receipt = self.state / "runs" / self.claim.name
        self.notes = self.receipt.with_suffix(".md")
        self.inputs = {"status": "planning_only", "handoff_id": "a" * 64,
                       "head": "b" * 40, "dispatch_audit": {"items": [], "status": "empty"}}
        self.save_claim()
        self.release()

    def save_claim(self):
        key = hashlib.sha256(json.dumps(self.inputs, sort_keys=True).encode()).hexdigest()
        self.original = dict(self.inputs, run_key=key, token=self.token, started_at=10)
        self.claim.write_text(json.dumps(self.original))

    def release(self, notes=b"Tests failed; review pending.", **changes):
        self.notes.write_bytes(notes)
        record = dict(self.original, action="finish", finished_at=11,
                      notes_sha256=hashlib.sha256(notes).hexdigest())
        self.receipt.write_text(json.dumps({**record, **changes}))

    def check(self, status):
        result = cycle.inspect_cycle(self.state, self.token)
        self.assertEqual(result["status"], status, result)
        return result

    def test_recorded_does_not_report_success_or_expose_notes(self):
        before = {p: p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        result = self.check("recorded")
        self.assertEqual(result["action"], "finish")
        self.assertNotIn("success", result)
        self.assertNotIn("Tests failed", json.dumps(result))
        self.assertEqual(before, {p: p.read_bytes() for p in self.state.rglob("*") if p.is_file()})
        self.inputs["head"] = "a" * 64
        self.save_claim()
        self.release(action="park", finished_at=10)
        self.assertEqual(self.check("recorded")["action"], "park")

    def test_draft_and_interrupted_release_remain_unconfirmed(self):
        self.active.write_bytes(self.claim.read_bytes())
        self.check("unconfirmed")
        self.receipt.unlink()
        self.check("unconfirmed")
        self.active.unlink()
        self.assertEqual(self.check("unconfirmed")["reason"], "missing_release")

    def test_new_owner_does_not_hide_older_release(self):
        self.active.write_text(json.dumps(dict(self.original, token="c" * 32)))
        self.check("recorded")
        self.active.write_text(json.dumps(dict(self.original, started_at=12)))
        self.check("invalid")

    def test_cross_cycle_changes_and_inconsistent_claim(self):
        for field, value in (("action", "passed"), ("token", "f" * 32), ("head", "c" * 40),
                             ("started_at", 9), ("finished_at", 9), ("finished_at", True),
                             ("dispatch_audit", {}), ("run_key", "a" * 64), ("extra", None)):
            with self.subTest(field=field):
                self.release(**{field: value})
                self.check("invalid")
        self.original["head"] = "f" * 40
        self.claim.write_text(json.dumps(self.original))
        self.release()
        self.check("invalid")
        self.claim.unlink()
        self.check("invalid")

    def test_missing_oversized_unreadable_or_changed_notes(self):
        for notes in (b"", b" \n", b"\xff", b"a" * (cycle.MAX_BYTES + 1)):
            self.release(notes)
            self.check("invalid")
        self.release()
        self.notes.write_text("other outcome")
        self.check("invalid")
        self.notes.unlink()
        self.check("invalid")
        self.notes.symlink_to(self.claim)
        self.check("invalid")

    def test_rejects_replaced_pair_even_when_notes_and_times_match(self):
        read_file = cycle._read

        def read(path):
            data = read_file(path)
            if path == self.notes:
                self.inputs["dispatch_audit"]["status"] = "incomplete"
                self.save_claim()
                self.release()
            return data

        with patch.object(cycle, "_read", side_effect=read):
            self.check("invalid")

    def test_recheck_and_invalid_json(self):
        def read(path):
            data = read_file(path)
            if path == self.notes:
                self.receipt.unlink()
            return data

        read_file = cycle._read
        with patch.object(cycle, "_read", side_effect=read):
            self.check("invalid")
        self.release()
        self.receipt.write_text('{"action":"finish",' + self.receipt.read_text()[1:])
        self.check("invalid")

    def test_cli_status_codes_and_token_validation(self):
        def invoke(token):
            out = io.StringIO()
            with redirect_stdout(out):
                code = cycle.main(["--state-dir", str(self.state), "--token", token])
            return code, json.loads(out.getvalue())["status"]

        self.assertEqual(invoke(self.token), (0, "recorded"))
        self.receipt.unlink()
        self.assertEqual(invoke(self.token), (1, "unconfirmed"))
        self.assertEqual(invoke("../" + self.token), (2, "invalid"))
