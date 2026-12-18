"""Synthetic deployment and scoped request collections."""
import unittest

from jjamtong.tools.evidence_web.flow_collect import compare_request_windows


def window_fixture(environment="east"):
    scope = dict(organization="studio", environment="east", service="mix")
    deployment = dict(scope, beforeBuild="a"*64, afterBuild="b"*64,
                      sourceSha256="c"*64, at="20", until="30", **{"from": "10"})

    def collection(build, log, rows):
        traces = [dict(traceSha256=key*64, startUnixNano=str(first),
                       endUnixNano=str(last), spanCount=1) for key, first, last in rows]
        return dict(scope, buildSha256=build*64, logSha256=log*64, traces=traces,
                    matchedSpans=len(rows), status="matched", mismatchedSpans=0,
                    conflictingSpans=0, rejectedBatches=0)

    before = collection("a", "d", [("1", 10, 11), ("2", 19, 20)])
    retry = collection("a", "e", [("1", 10, 11)])
    after = collection("b", "f", [("3", 20, 23), ("4", 22, 29), ("5", 30, 31)])
    after["environment"] = environment
    return dict(collections=[before, retry, after], deployment=deployment,
                grants={("studio", "east", "mix", key*64) for key in "ab"})


class RequestWindowsTest(unittest.TestCase):
    def test_boundaries_and_overlapping_logs(self):
        args = window_fixture()
        result = compare_request_windows(**args)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["excluded"], 2)
        self.assertEqual(result["before"], dict(buildSha256="a"*64, requests=1,
                         duplicates=1, firstUnixNano="10", lastUnixNano="11"))
        self.assertEqual(result["after"], dict(buildSha256="b"*64, requests=2,
                         duplicates=0, firstUnixNano="20", lastUnixNano="29"))
        args["collections"].reverse()
        self.assertEqual(compare_request_windows(**args), result)

    def test_missing_partial_and_conflicting_samples(self):
        self.assertEqual(compare_request_windows(None, None)["status"], "unknown")
        args = window_fixture()
        args["collections"].pop()
        result = compare_request_windows(**args)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["after"]["firstUnixNano"])
        args["collections"][1]["traces"][0]["endUnixNano"] = "12"
        self.assertEqual(compare_request_windows(**args)["reason"], "conflicting-trace")
        args["deployment"]["at"] = "30"
        self.assertEqual(compare_request_windows(**args)["status"], "unknown")

    def test_unknown_coverage_is_not_zero(self):
        args = window_fixture()
        args["collections"][0]["rejectedBatches"] = None
        self.assertEqual(compare_request_windows(**args)["status"], "unknown")

    def test_no_cross_scope_or_build_comparison(self):
        self.assertEqual(compare_request_windows(**window_fixture("west"))["status"], "mismatch")
        args = window_fixture()
        args["collections"][-1]["buildSha256"] = "a"*64
        self.assertEqual(compare_request_windows(**args)["reason"], "deployment-build")
        args["grants"] = set()
        self.assertEqual(compare_request_windows(**args), dict(status="restricted"))
