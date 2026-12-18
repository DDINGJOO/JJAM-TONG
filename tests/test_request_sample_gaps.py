"""Synthetic scoped request samples and independent collection intervals."""
import unittest

from jjamtong.tools.evidence_web.flow_collect import request_sample_gaps


def sample_fixture():
    scope = dict(organization="north", environment="lab", service="press", buildSha256="b"*64)
    traces = [dict(traceSha256=key*64, spanCount=1, startUnixNano=str(a), endUnixNano=str(b))
              for key, a, b in [("1", 10, 11), ("1", 10, 11), ("2", 19, 20),
                                ("3", 30, 39), ("4", 45, 46)]]
    record = dict(scope, status="matched", traces=traces, matchedSpans=len(traces),
                  logSha256="a"*64, mismatchedSpans=0, rejectedBatches=0, conflictingSpans=0,
                  coverage=[{"from": 15, "until": 32}, {"from": 10, "until": 19}])
    return dict(record=record, query={**scope, "from": 10, "until": 45, "width": 10},
                grants={tuple(scope.values())})


class RequestSampleGapsTest(unittest.TestCase):
    def test_deduplicate_and_separate_coverage_from_samples(self):
        args = sample_fixture()
        result = request_sample_gaps(**args)
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["duplicates"], result["excluded"]), (1, 2))
        self.assertEqual([(w["requests"], w["coverage"]) for w in result["windows"]],
                         [(1, "covered"), (0, "covered"), (1, "partial"), (0, "unknown")])
        self.assertEqual(result["windows"][-1]["untilUnixNano"], "45")
        args["record"]["traces"].reverse()
        self.assertEqual(request_sample_gaps(**args), result)

    def test_empty_and_unknown_collection(self):
        args = sample_fixture()
        args["record"].update(traces=[], matchedSpans=0, status="unresolved")
        self.assertEqual(request_sample_gaps(**args)["status"], "partial")
        del args["record"]["coverage"]
        for window in request_sample_gaps(**args)["windows"]:
            self.assertEqual(window["coverage"], "unknown")
        self.assertEqual(request_sample_gaps(None, None)["status"], "unknown")

    def test_complete_sample_and_limits(self):
        args = sample_fixture()
        args["record"].update(traces=args["record"]["traces"][:1], matchedSpans=1)
        args["query"]["until"] = 20
        self.assertEqual(request_sample_gaps(**args)["status"], "sampled")
        for width in (0, True, 1):
            args["query"].update(width=width, until=75)
            self.assertEqual(request_sample_gaps(**args)["status"], "unknown")

    def test_conflicting_samples_and_scope(self):
        args = sample_fixture()
        args["record"]["traces"][1]["endUnixNano"] = "12"
        self.assertEqual(request_sample_gaps(**args)["reason"], "conflicting-trace")
        for key, value in (("buildSha256", "c"*64), ("environment", "other")):
            args = sample_fixture()
            args["record"][key] = value
            self.assertEqual(request_sample_gaps(**args)["status"], "mismatch")
        args["grants"] = set()
        self.assertEqual(request_sample_gaps(**args), {"status": "restricted"})
