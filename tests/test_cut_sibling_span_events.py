from dataclasses import replace
import unittest

from tests.test_cut_sibling_request_spans import digest, span_inputs
from jjamtong.tools.evidence_web.flow_join import (
    SharedAssetEvent, query_cut_sibling_request_spans, query_cut_sibling_span_events,
)


def event_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_cut_sibling_requests": evidence["componentDependencyCutSiblingRequests"]})
    data, kw = span_inputs(previous)
    page = (query_cut_sibling_request_spans(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_sibling_request_spans"]["converging"])
    ok, failed, _ = kw["sibling_spans"]
    events = [SharedAssetEvent(s.execution, s.asset, "monitor", ref, s.request.occurred_at,
                               s.request.occurred_at + 1, s.request.collected_at, s.generation)
              for s, ref in ((ok, "baseline"), (failed, "incident"))]
    scope = ok.execution, ok.asset, ok.generation
    grants = {scope: {(e.source, e.reference) for e in events}}
    return data, dict(kw, sibling_spans_page=page, sibling_events=events,
                      sibling_event_grants=grants, sibling_event_coverage="complete")


def span_event_sample(evidence):
    data, kw = event_inputs(evidence)
    ok, failed = kw["sibling_events"]
    scope, = kw["sibling_event_grants"]

    def query(**patch):
        return query_cut_sibling_span_events(data, **dict(kw, **patch))

    return dict(actual=query_cut_sibling_span_events(data), converging=query(),
                empty=query(sibling_events=[]), gap=query(sibling_event_coverage="partial"),
                late=query(sibling_events=[replace(failed, known_at=13)]),
                replacement=query(sibling_events=[replace(failed, generation="new")]),
                conflict=query(sibling_events=[failed, replace(failed, valid_until=14)]),
                restricted=query(sibling_event_grants={scope: {(ok.source, ok.reference)}}),
                mismatch=query(sibling_spans_page={}))


class SiblingSpanEventTest(unittest.TestCase):
    def test_time_overlap_is_not_causation(self):
        results = span_event_sample(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("complete", "time_overlap", "unknown", "unknown"),
                         (page["status"], page["relation"], page["causation"], page["execution"]))
        ok, failed = page["deployments"][0]["references"]
        self.assertEqual(("success", "failure"), (ok["outcome"], failed["outcome"]))
        self.assertEqual([False], [s["error"] for s in ok["spans"]])
        self.assertEqual([False, True], sorted(s["error"] for s in failed["spans"]))
        for request, label in ((ok, "baseline"), (failed, "incident")):
            for span in request["spans"]:
                event, = span["events"]
                self.assertEqual((digest("monitor"), digest(label)),
                                 (event["sourceSha256"], event["referenceSha256"]))
        self.assertEqual("empty", results["empty"]["status"])
        for name, status in (("gap", "partial"), ("late", "partial"), ("replacement", "partial"),
                             ("conflict", "conflict"), ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, results[name]["status"])
            self.assertNotIn("deployments", results[name])
        self.assertEqual({"origin": "synthetic", "status": "restricted"}, results["restricted"])

    def test_scope_replay_and_boundaries(self):
        data, kw = event_inputs()
        ok, failed = kw["sibling_events"]

        def query(**patch):
            return query_cut_sibling_span_events(data, **dict(kw, **patch))

        outside = replace(failed, valid_from=1, valid_until=2)
        self.assertEqual("empty", query(sibling_events=[outside])["status"])
        for events in ([outside, failed], [failed, outside]):
            result = query(sibling_events=events)
            self.assertEqual("conflict", result["status"])
            self.assertNotIn("deployments", result)
            denied = query(sibling_events=events, sibling_event_grants={
                next(iter(kw["sibling_event_grants"])): {(ok.source, ok.reference)}})
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, denied)

        others = [replace(failed, execution=replace(failed.execution, **{k: "other"}))
                  for k in ("organization", "environment", "service", "build", "deployment")]
        others.append(replace(failed, execution=replace(failed.execution, resource=("eks", "x", "y"))))
        self.assertEqual("empty", query(sibling_events=others)["status"])
        self.assertEqual(query(), query(sibling_events=others + [failed, ok, failed]))
        self.assertEqual("restricted", query(sibling_span_grants=set())["status"])
        self.assertEqual("restricted", query(sibling_events=[replace(failed, source="other")])["status"])
        self.assertEqual("partial", query(sibling_events=[replace(ok, valid_from=True)])["status"])
        self.assertEqual("partial", query(sibling_events=[replace(ok, valid_from=ok.valid_until)])["status"])
        first = kw["sibling_spans"][0]
        # The first call ends just short of or exactly at the next whole second.
        for end, amount in ((12 * 10**9 - 1, 1), (12 * 10**9, 2)):
            calls = [replace(first, start_ns=first.start_ns + 1, end_ns=end)]
            upstream = {k: v for k, v in kw.items() if not k.startswith("sibling_event") and k != "sibling_spans_page"}
            replay = query_cut_sibling_request_spans(data, **dict(upstream, sibling_spans=calls))
            result = query(sibling_spans=calls, sibling_spans_page=replay)
            span, = result["deployments"][0]["references"][0]["spans"]
            self.assertEqual(amount, len(span["events"]))
            self.assertEqual("unverified_sibling_spans", query(sibling_spans=calls)["reason"])
