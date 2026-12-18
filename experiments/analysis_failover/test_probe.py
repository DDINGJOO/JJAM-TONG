"""Counterexamples for the missing call and the HTTP refusal to switch."""
import unittest

from .probe import check_rejection, check_rows


class RestoreTests(unittest.TestCase):
    def test_only_the_selected_call_may_be_missing(self):
        first = ("alpha", "parser", 0)
        missing = ("alpha", "walker", 0)
        sibling = ("alpha", "walker", 1)
        other = ("beta", "walker", 0)
        primary = [first, missing, sibling, other]
        check_rows(primary, [first, sibling, other], missing)
        for partial in (
            primary,
            [first, sibling],
            [missing, sibling, other],
            [first, missing, other],
            [first, missing, sibling],
            [first, sibling, sibling],
            [first, sibling, ("gamma", "walker", 0)],
            [first, sibling, other, other],
        ):
            with self.subTest(partial=partial), self.assertRaises(AssertionError):
                check_rows(primary, partial, missing)

    def test_no_evidence_of_the_requested_call(self):
        rows = [("beta", "walker", 0)]
        with self.assertRaises(AssertionError):
            check_rows(rows, rows, ("alpha", "walker", 0))

    def test_mismatch_must_leave_primary_selected_and_return_no_graph(self):
        refusal = {"error": "VERSION_MISMATCH", "message": "Unequal evidence"}
        check_rejection((409, refusal), "primary")
        for source in ("standby", "denied", None):
            with self.subTest(source=source), self.assertRaises(AssertionError):
                check_rejection((409, refusal), source)
        for response in (
            (200, refusal),
            (503, refusal),
            (409, dict(refusal, error="ACCESS_DENIED")),
            (409, dict(refusal, graph={"methods": [["unexpected"]]})),
            (409, {"error": "VERSION_MISMATCH"}),
            (409, dict(refusal, message="")),
            (409, dict(refusal, message=["unexpected"])),
            (409, None),
        ):
            with self.subTest(response=response), self.assertRaises(AssertionError):
                check_rejection(response, "primary")
