from dataclasses import replace
import unittest

from tests.test_cut_successor_event_intervals import digest, interval_inputs
from jjamtong.tools.evidence_web.flow_join import (
    RequestCollectionWindow, query_cut_interval_request_outcomes, query_cut_successor_event_intervals,
)


def outcome_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_successor_event_recurrence": evidence["componentDependencyCutSuccessorEventRecurrence"]})
    data, kw = interval_inputs(previous)
    page = (query_cut_successor_event_intervals(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_successor_event_intervals"]["converging"])
    before, after = kw["consumer_requests"][0], kw["successor_requests"][1]
    failed = replace(before, request=replace(before.request, occurred_at=13, collected_at=14, request_id="delayed"))
    ok = kw["followup_requests"][-1]
    windows = [RequestCollectionWindow(row.execution, row.asset, row.generation, source, start, end, 15)
               for row, source, start, end in ((before, "prior-log", 12, 14), (after, "next-log", 14, 15))]
    grants = {(w.execution, w.asset, w.generation) for w in windows}
    return data, dict(kw, event_intervals_page=page, request_windows=windows, interval_request_grants=grants,
                      interval_requests=[before, failed, ok, after])


def sample(evidence=None):
    data, kw = outcome_inputs(evidence)
    before, failed, ok, after = kw["interval_requests"]
    old, new = kw["request_windows"]
    left, right = kw["collection_windows"]
    missing = [replace(left, valid_until=13), right]
    replay = {k: v for k, v in kw.items() if k not in (
        "event_intervals_page", "request_windows", "interval_request_grants", "interval_requests")}
    event_gap = (query_cut_successor_event_intervals(data, **dict(replay, collection_windows=missing))
                 if evidence is None else evidence["parallel"]["pm_core_cut_successor_event_intervals"]["gap"])

    def query(**patch):
        return query_cut_interval_request_outcomes(data, **dict(kw, **patch))

    return dict(actual=query_cut_interval_request_outcomes(data), converging=query(),
                empty=query(interval_requests=[before, after]),
                gap=query(interval_requests=[before, after], request_windows=[replace(old, valid_until=13), new]),
                eventGap=query(collection_windows=missing, event_intervals_page=event_gap),
                late=query(interval_requests=[before, replace(failed, request=replace(failed.request, collected_at=16)),
                                              ok, after]),
                mismatch=query(event_intervals_page={}), restricted=query(interval_request_grants=set()))


class IntervalRequestTest(unittest.TestCase):
    def test_independent_registers(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["converging"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["recovery"], page["causation"]))
        old, mid, new = page["intervals"]
        self.assertEqual((13, 14, "unobserved", "complete"),
                         tuple(mid[k] for k in ("validFrom", "validUntil", "eventStatus", "status")))
        self.assertEqual(["failure", "success"], [r["outcome"] for r in mid["requests"]])
        self.assertEqual(digest("delayed"), mid["requests"][0]["referenceSha256"])
        self.assertEqual([digest("prior-log")], mid["coverageSources"])
        self.assertNotEqual(old["generationSha256"], new["generationSha256"])
        self.assertEqual((14, digest("new-14")), (new["validFrom"], new["requests"][0]["referenceSha256"]))
        self.assertEqual([digest("next-log")], new["coverageSources"])
        for case in ("empty", "gap"):
            row = result[case]["intervals"][1]
            self.assertEqual((case, []), (row["status"], row["requests"]))
        missing = result["eventGap"]["intervals"][1]
        self.assertEqual(("gap", "complete", mid["requests"]),
                         (missing["eventStatus"], missing["status"], missing["requests"]))
        self.assertEqual("late_interval_request", result["late"]["reason"])
        self.assertEqual("unknown", result["mismatch"]["status"])
        self.assertEqual(dict(origin="synthetic", status="restricted"), result["restricted"])

    def test_scope_and_identity(self):
        data, kw = outcome_inputs()
        before, failed, ok, after = rows = kw["interval_requests"]
        old, new = kw["request_windows"]

        def query(**patch):
            return query_cut_interval_request_outcomes(data, **dict(kw, **patch))

        self.assertEqual(query(), query(interval_requests=rows + [failed]))
        self.assertEqual("conflict", query(interval_requests=rows + [replace(failed, outcome="success")])["status"])
        for field in ("organization", "environment", "build", "deployment", "service"):
            other = replace(failed.execution, **{field: "elsewhere"})
            self.assertEqual("request_binding_mismatch",
                             query(interval_requests=[before, replace(failed, execution=other), after])["reason"])
        self.assertEqual("request_binding_mismatch",
                         query(request_windows=[old, replace(new, generation=old.generation)])["reason"])
        self.assertEqual("request_binding_mismatch",
                         query(interval_requests=[before, replace(ok, generation=new.generation), after])["reason"])
        for subset in ([before], [after], [before, replace(after, outcome="success")]):
            self.assertEqual("unverified_request_anchor", query(interval_requests=subset)["reason"])
        self.assertEqual("restricted", query(interval_request_grants={(old.execution, old.asset, old.generation)})["status"])
        self.assertEqual("unknown", query(event_recurrence_page={})["status"])
        self.assertEqual("gap", query(request_windows=[new])["intervals"][1]["status"])
