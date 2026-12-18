"""Counterexamples for delayed replay and paired graph request accounting."""
import unittest

from jjamtong.platform.evidence.test_contracts import method, rehash, sample
from .probe import check_counts, check_pending


class PendingTests(unittest.TestCase):
    def test_only_explicit_replay_delay_without_graph_is_pending(self):
        expected = {"error": "REPLICA_NOT_READY", "message": "Replay pending"}
        check_pending(503, expected)
        for status, body in (
            (200, expected), (503, None), (503, {"error": "REPLICA_NOT_READY"}),
            (503, dict(expected, error="DATABASE_UNAVAILABLE")),
            (503, dict(expected, message="")), (503, dict(expected, message=1)),
            (503, dict(expected, methods=[])), (503, dict(expected, diagnostics=None)),
        ):
            with self.subTest(status=status, body=body), self.assertRaises(AssertionError):
                check_pending(status, body)


class CountTests(unittest.TestCase):
    def setUp(self):
        first, second = sample("before"), sample("after")
        first["staticEvidence"]["wala"]["unresolved"] = [
            {"caller": method("entry"), "reason": "call-resolution-failed"}]
        overload = method("entry", "(I)V")
        second["methods"].append(overload)
        second["staticEvidence"]["javaparser"]["methods"].append(overload)
        self.pair = [rehash(first), rehash(second)]
        # Three WALA roots plus four JavaParser roots. Only one run has the overload.
        self.counts = dict(STATIC_CANDIDATES=12, PARTIAL=1, UNRESOLVED=1, rejected=14)

    def test_union_keeps_overloads_and_separates_analyzers_in_either_order(self):
        check_counts(self.pair, self.counts)
        check_counts(self.pair[::-1], self.counts)
        check_counts([sample("one"), sample("two")], dict(STATIC_CANDIDATES=12, rejected=12))

    def test_missing_requests_and_balanced_miscounts_fail(self):
        for changes in (dict(rejected=13), dict(STATIC_CANDIDATES=11),
                        dict(rejected=15, STATIC_CANDIDATES=11),
                        dict(STATIC_CANDIDATES=10, rejected=12), dict(unknown=0),
                        dict(PARTIAL=-1, STATIC_CANDIDATES=14),
                        dict(PARTIAL=True), dict(rejected=14.0)):
            with self.subTest(changes=changes), self.assertRaises(AssertionError):
                check_counts(self.pair, dict(self.counts, **changes))
