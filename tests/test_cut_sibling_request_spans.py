from dataclasses import replace
import unittest

from tests.test_dependency_cut_sibling_requests import digest, sibling_request_sample
from jjamtong.tools.evidence_web.flow_join import (
    SiblingRequestSpan, query_cut_sibling_request_spans, query_dependency_cut_sibling_requests,
)


def span_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_cut_sibling_deployments": evidence["componentDependencyCutSiblings"]})
    data, kw = sibling_request_sample(previous)
    page = (query_dependency_cut_sibling_requests(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_dependency_cut_sibling_requests"]["converging"])
    ok, failed = kw["sibling_requests"]

    def span(item, ref, call, error):
        start = item.request.occurred_at * 10**9
        return SiblingRequestSpan(item.execution, item.request, "collector", ref, start, start, 12,
                                  item.asset, item.generation, call, error)

    calls = [span(ok, "a", "lookup", False), span(failed, "b", "lookup", True),
             span(failed, "c", "validate", False)]
    grants = {(s.execution, s.asset, s.generation, s.request) for s in calls}
    return data, dict(kw, sibling_requests_page=page, sibling_spans=calls,
                      sibling_span_grants=grants, sibling_span_coverage="complete")


def request_span_sample(evidence):
    data, kw = span_inputs(evidence)
    ok, failed, _ = kw["sibling_spans"]

    def query(**patch):
        return query_cut_sibling_request_spans(data, **dict(kw, **patch))

    return dict(actual=query_cut_sibling_request_spans(data), converging=query(),
                empty=query(sibling_spans=[]), gap=query(sibling_span_coverage="partial"),
                late=query(sibling_spans=[replace(ok, collected_at=13)]),
                otherSource=query(sibling_spans=[replace(ok, request=replace(ok.request, source="other"))]),
                replacement=query(sibling_spans=[replace(failed, generation="other")]),
                conflict=query(sibling_spans=[failed, replace(failed, error=False)]),
                restricted=query(sibling_span_grants={(ok.execution, ok.asset, ok.generation, ok.request)}),
                mismatch=query(sibling_requests_page={}))


class SiblingSpanTest(unittest.TestCase):
    def test_request_comparison(self):
        results = request_span_sample(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["execution"], page["causation"]))
        row, = page["deployments"]
        ok, failed = row["references"]
        self.assertEqual(("success", "failure"), (ok["outcome"], failed["outcome"]))
        self.assertEqual([False], [s["error"] for s in ok["spans"]])
        self.assertEqual(2, len(failed["spans"]))
        fault, = [s for s in failed["spans"] if s["error"]]
        self.assertEqual((digest("lookup"), digest("collector"), digest("b")),
                         (fault["operationSha256"], fault["sourceSha256"], fault["referenceSha256"]))
        for key in ("empty", "otherSource"):
            self.assertEqual("empty", results[key]["status"])
            self.assertTrue(all(r["spans"] == [] for r in results[key]["deployments"][0]["references"]))
        for key, status in (("gap", "partial"), ("late", "partial"), ("replacement", "partial"),
                            ("conflict", "conflict"), ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("deployments", results[key])
        self.assertEqual("late_sibling_span", results["late"]["reason"])
        self.assertEqual("unmatched_span_binding", results["replacement"]["reason"])

    def test_execution_and_time(self):
        data, kw = span_inputs()
        ok, failed, _ = kw["sibling_spans"]

        def query(**patch):
            return query_cut_sibling_request_spans(data, **dict(kw, **patch))

        unrelated = [replace(ok, execution=replace(ok.execution, **{k: "other"}))
                     for k in ("organization", "environment", "service", "build", "deployment")]
        unrelated.append(replace(ok, execution=replace(ok.execution, resource=("ecs", "different", "pod"))))
        self.assertEqual("empty", query(sibling_spans=unrelated)["status"])
        self.assertEqual(query(), query(sibling_spans=unrelated + list(reversed(kw["sibling_spans"])) + [ok]))
        for span in (replace(ok, start_ns=ok.start_ns - 1), replace(ok, end_ns=13 * 10**9),
                     replace(failed, asset=("other",)), replace(ok, request=replace(ok.request, occurred_at=9))):
            self.assertEqual("partial", query(sibling_spans=[span])["status"])
        self.assertEqual("restricted", query(sibling_request_grants=set())["status"])
        self.assertEqual("unverified_sibling_deployments", query(sibling_page={})["reason"])
