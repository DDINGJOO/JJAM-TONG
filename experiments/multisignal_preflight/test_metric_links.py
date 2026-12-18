"""A span identifier alone cannot establish a metric exemplar's trace."""
import unittest

from experiments.multisignal_preflight.evaluator import evaluate


def sample(signal, link, window=0):
    return {
        "request": {"tenant": "blue", "build": "new", "at": "2026-07-12T00:00:02Z",
                    "authorization": {"state": "GRANTED", "tenant": "blue"},
                    "requiredSignals": [signal], "correlation": link, "windowSeconds": window},
        "evidence": [{"signal": signal, "tenant": "blue", "build": "new",
                      "observedAt": "2026-07-12T00:00:00Z", "available": True,
                      "sourceRef": "independent-sample", "link": dict(link)}],
    }


class MetricLinkTests(unittest.TestCase):
    def test_span_only_metric_keeps_independent_time_candidate(self):
        link = {"spanId": "unscoped"}
        missing = evaluate(sample("metrics", link))
        self.assertEqual(("UNRESOLVED", []), (missing["relation"], missing["sourceRefs"]))
        candidate = evaluate(sample("metrics", link, window=2))
        self.assertEqual(("TIME_WINDOW_CANDIDATE", ["independent-sample"]),
                         (candidate["relation"], candidate["sourceRefs"]))

    def test_matching_metric_trace_and_non_metric_span_remain_direct(self):
        for signal, link in (("metrics", {"traceId": "context"}),
                             ("metrics", {"traceId": "context", "spanId": "part"}),
                             ("traces", {"spanId": "part"})):
            with self.subTest(signal=signal, link=link):
                self.assertEqual("DIRECT", evaluate(sample(signal, link))["relation"])
