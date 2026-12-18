from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_impact_requests import request_sample
from jjamtong.tools.evidence_web.flow_join import (
    RequestSegment, query_component_impact_requests, query_component_request_segments,
)


def segment_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_deployment_impact": evidence["componentImpact"]})
    data, kw = request_sample(prior)
    page = (query_component_impact_requests(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_impact_requests"]["synthetic"])
    run, request = kw["impact_requests"][0]
    first = RequestSegment(run, request, "collector", "read", 9_000_000_000, 9_000_000_025, 11)
    spans = [first, replace(first, reference="write", source="agent"),
             replace(first, reference="cache", end_ns=first.end_ns - 10)]
    for change in (dict(organization="outside"), dict(environment="other"), dict(build="d"*64),
                   dict(resource=("kubernetes", "west", "older"))):
        other = replace(run, **change)
        spans.append(replace(first, execution=other, request=replace(request, resource=other.resource),
                             reference="slower", end_ns=first.end_ns + 100))
    return data, dict(kw, impact_requests_page=page, impact_request=page["references"][0],
                      trace_segments=spans, trace_grants={(run, request)}, trace_coverage="complete")


def segment_results(evidence):
    data, kw = segment_sample(evidence)
    first = kw["trace_segments"][0]

    def query(**changes):
        return query_component_request_segments(data, **dict(kw, **changes))

    return dict(actual=query_component_request_segments(data), synthetic=query(),
                empty=query(trace_segments=kw["trace_segments"][3:]), missing=query(trace_segments=None),
                partial=query(trace_coverage="partial"), late=query(trace_segments=[replace(first, collected_at=13)]),
                restricted=query(trace_grants=set()),
                mismatch=query(impact_request=dict(kw["impact_request"], occurredAt=10)))


class RequestSegmentsTest(unittest.TestCase):
    def test_ties_and_scope(self):
        results = segment_results(None)
        page = results["synthetic"]
        self.assertEqual("missing_scope", results["actual"]["reason"])
        self.assertEqual(("complete", 3, "unknown", "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "count", "execution", "propagation", "causation")))
        self.assertCountEqual([("25", True), ("25", True), ("15", False)],
                              [(r["durationNs"], r["longest"]) for r in page["references"]])
        self.assertEqual({sha256(s).hexdigest() for s in (b"agent", b"collector")},
                         {r["sourceSha256"] for r in page["references"]})
        self.assertEqual("empty", results["empty"]["status"])
        self.assertEqual({"origin": "synthetic", "status": "restricted"}, results["restricted"])
        for key, reason in (("missing", "trace_gap"), ("partial", "incomplete_trace"),
                            ("late", "late_segment"), ("mismatch", "unverified_impact_request")):
            self.assertEqual(reason, results[key]["reason"])
            self.assertNotIn("references", results[key])

    def test_replay_and_integrity(self):
        data, kw = segment_sample()
        first = kw["trace_segments"][0]

        def query(**changes):
            return query_component_request_segments(data, **dict(kw, **changes))

        for key in ("event_grants", "impact_request_grants", "impact_grants"):
            self.assertEqual("restricted", query(**{key: set()})["status"])
        page = dict(kw["impact_requests_page"], knownAt=14)
        self.assertEqual("unverified_impact_request", query(impact_requests_page=page)["reason"])
        self.assertEqual("conflicting_segment",
                         query(trace_segments=[first, replace(first, end_ns=first.end_ns+1)])["reason"])
        self.assertEqual(1, query(trace_segments=[first, first])["count"])
        for patch in (dict(source=""), dict(end_ns=first.start_ns-1), dict(collected_at=True)):
            self.assertEqual("incomplete_trace", query(trace_segments=[replace(first, **patch)])["reason"])
        wrong = replace(first, request=replace(first.request, occurred_at=10))
        self.assertEqual("unverified_impact_request", query(trace_segments=[wrong])["reason"])
