from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_request_segments import segment_sample
from jjamtong.tools.evidence_web.flow_join import (
    MethodLocation, SegmentMethod, query_component_request_segments, query_component_segment_methods,
)


def method_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_impact_requests": evidence["componentImpactRequests"]})
    data, kw = segment_sample(prior)
    page = (query_component_request_segments(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_request_segments"]["synthetic"])
    span, tied, *others = kw["trace_segments"]
    selected = next(row for row in page["references"]
                    if row["referenceSha256"] == sha256(span.reference.encode()).hexdigest())
    method = SegmentMethod(span, "shipping", "lookup()", "probe", 11, "observed")
    loc = MethodLocation(span.execution, method.module, method.method, "source:17", "index", 12)
    methods = [method, replace(method, kind="static", method="candidate()")] + [
        replace(method, segment=s, method="other()") for s in [tied] + others]
    locations = [loc, replace(loc, module="billing", location="alternate")] + [
        replace(loc, execution=s.execution, location="other") for s in others[1:]]
    return data, dict(kw, segments_page=page, selected_segment=selected, methods=methods,
                      method_coverage="complete", method_grants={span}, locations=locations)


def method_results(evidence):
    data, kw = method_sample(evidence)
    loc = kw["locations"][0]

    def query(**changes):
        return query_component_segment_methods(data, **dict(kw, **changes))

    return dict(actual=query_component_segment_methods(data), synthetic=query(),
                empty=query(methods=kw["methods"][1:]), missing=query(trace_segments=None),
                gap=query(methods=None), unmapped=query(locations=None),
                conflict=query(locations=[loc, replace(loc, location="another:15")]),
                restricted=query(method_grants=set()),
                mismatch=query(selected_segment=dict(kw["selected_segment"], longest=False)))


class SegmentMethodsTest(unittest.TestCase):
    def test_selection(self):
        results = method_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 1, "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "count", "execution", "causation")))
        row, = page["references"]
        for name, value in (("method", b"lookup()"), ("module", b"shipping"), ("source", b"probe")):
            self.assertEqual(sha256(value).hexdigest(), row[name + "Sha256"])
        self.assertEqual("matched", row["mapping"])
        self.assertEqual([dict(locationSha256=sha256(b"source:17").hexdigest(),
                               sourceSha256=sha256(b"index").hexdigest(), knownAt=12)], row["locations"])
        self.assertEqual("empty", results["empty"]["status"])
        for key, status, count in (("unmapped", "unknown", 0), ("conflict", "conflict", 2)):
            self.assertEqual("partial", results[key]["status"])
            ref, = results[key]["references"]
            self.assertEqual((status, count), (ref["mapping"], len(ref["locations"])))
        for key, reason in (("missing", "trace_gap"), ("gap", "method_gap"),
                            ("mismatch", "unverified_segment")):
            self.assertEqual(reason, results[key]["reason"])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_replay_and_cutoff(self):
        data, kw = method_sample()
        def query(**changes):
            return query_component_segment_methods(data, **dict(kw, **changes))
        for key in ("trace_grants", "event_grants", "impact_grants"):
            self.assertEqual("restricted", query(**{key: set()})["status"])
        self.assertEqual("unverified_segment",
                         query(segments_page=dict(kw["segments_page"], knownAt=13))["reason"])
        self.assertEqual("method_gap", query(methods=[replace(kw["methods"][0], collected_at=13)])["reason"])
        late = replace(kw["locations"][0], known_at=13)
        self.assertEqual("unknown", query(locations=[late])["references"][0]["mapping"])
        tied = kw["trace_segments"][1]
        self.assertEqual("restricted", query(method_grants={tied})["status"])
