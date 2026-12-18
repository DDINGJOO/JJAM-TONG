from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_segment_methods import method_sample
from jjamtong.tools.evidence_web.flow_join import (
    DirectCall, query_component_method_callers, query_component_segment_methods,
)


def caller_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_request_segments": evidence["componentRequestSegments"]})
    data, kw = method_sample(prior)
    page = (query_component_segment_methods(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_segment_methods"]["synthetic"])
    target = kw["methods"][0]
    edge = DirectCall(target, "cart", "submit()", "probe-a", 11, "observed")
    calls = [edge, replace(edge, caller_module="store", caller_method="save()", source="probe-b"),
             replace(edge, kind="static", caller_method="guess()")]
    calls.extend(replace(edge, callee=replace(target, segment=span), caller_method="other()")
                 for span in kw["trace_segments"][1:])
    return data, dict(kw, methods_page=page, selected_method=page["references"][0],
                      calls=calls, call_grants={target}, call_coverage="complete")


def caller_results(evidence):
    data, kw = caller_sample(evidence)

    def query(**changes):
        return query_component_method_callers(data, **dict(kw, **changes))

    return dict(actual=query_component_method_callers(data), synthetic=query(),
                empty=query(calls=kw["calls"][2:]), gap=query(calls=None),
                missing=query(methods=None), restricted=query(call_grants=set()),
                mismatch=query(selected_method=dict(kw["selected_method"], moduleSha256="0"*64)))


class MethodCallersTest(unittest.TestCase):
    def test_direct_edges(self):
        results = caller_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 2, "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "count", "causation", "execution")))
        self.assertCountEqual(
            [dict(moduleSha256=sha256(m).hexdigest(), methodSha256=sha256(f).hexdigest(),
                  sourceSha256=sha256(s).hexdigest(), collectedAt=11)
             for m, f, s in [(b"cart", b"submit()", b"probe-a"), (b"store", b"save()", b"probe-b")]],
            page["references"])
        self.assertEqual("empty", results["empty"]["status"])
        for key, reason in (("gap", "call_gap"), ("missing", "method_gap"), ("mismatch", "unverified_method")):
            self.assertEqual(reason, results[key]["reason"])
            self.assertNotIn("references", results[key])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_selection_and_coverage(self):
        data, kw = caller_sample()
        edge = kw["calls"][0]

        def query(**changes):
            return query_component_method_callers(data, **dict(kw, **changes))

        self.assertEqual(1, query(calls=[edge, edge])["count"])
        self.assertEqual("call_gap", query(call_coverage="partial")["reason"])
        for patch in (dict(source=""), dict(collected_at=13), dict(collected_at=8), dict(kind="unknown")):
            self.assertEqual("call_gap", query(calls=[replace(edge, **patch)])["reason"])
        for key in ("event_grants", "method_grants", "trace_grants"):
            self.assertEqual("restricted", query(**{key: set()})["status"])
        self.assertEqual("restricted", query(call_grants={kw["calls"][3].callee})["status"])
        self.assertEqual("unverified_method", query(methods_page=dict(kw["methods_page"], knownAt=13))["reason"])
        peer = replace(edge.callee, method="next()")
        methods = [edge.callee, peer]
        context = {k: v for k, v in kw.items() if k not in
                   ("methods_page", "selected_method", "calls", "call_grants", "call_coverage")}
        page = query_component_segment_methods(data, **dict(context, methods=methods))
        self.assertEqual(2, page["count"])
        self.assertEqual("empty", query(methods=methods, methods_page=page,
                                        calls=[replace(edge, callee=peer)])["status"])
