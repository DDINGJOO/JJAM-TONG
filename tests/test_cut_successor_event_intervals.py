from dataclasses import replace
import unittest

from tests.test_cut_successor_event_recurrence import digest, recurrence_inputs
from jjamtong.tools.evidence_web.flow_join import (
    EventCollectionWindow, query_cut_successor_event_intervals, query_cut_successor_event_recurrence,
)


def interval_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_successor_owner_change": evidence["componentDependencyCutSuccessorOwnerChange"]})
    data, kw = recurrence_inputs(previous)
    page = (query_cut_successor_event_recurrence(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_successor_event_recurrence"]["converging"])
    old, new = kw["selected_classification"], kw["successor_events"][0]
    windows = [EventCollectionWindow(e.execution, e.asset, e.generation, old.type_source, source, start, end, 15)
               for e, source, start, end in ((old.event, "old-register", 12, 14), (new.event, "new-register", 14, 15))]
    return data, dict(kw, event_recurrence_page=page, collection_windows=windows, other_retired_events=[])


def sample(evidence=None):
    data, kw = interval_inputs(evidence)
    old, new = kw["collection_windows"]
    selected = kw["selected_classification"]

    def query(**patch):
        return query_cut_successor_event_intervals(data, **dict(kw, **patch))

    return dict(actual=query_cut_successor_event_intervals(data), converging=query(),
                gap=query(collection_windows=[replace(old, valid_until=13), new]),
                late=query(other_retired_events=[replace(selected, classified_at=16)]),
                mismatch=query(event_recurrence_page={}), restricted=query(classification_grants=set()))


class EventIntervalsTest(unittest.TestCase):
    def test_negative_evidence(self):
        results = sample()
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual("complete", page["status"])
        self.assertEqual([("retired", 12, 13, "observed"), ("retired", 13, 14, "unobserved"),
                          ("successor", 14, 15, "observed")],
                         [(r["side"], r["validFrom"], r["validUntil"], r["status"]) for r in page["intervals"]])
        self.assertEqual([digest("old-register")], page["intervals"][1]["coverageSources"])
        self.assertEqual(digest("observation"), page["events"][page["intervals"][2]["eventIndexes"][0]]["referenceSha256"])
        self.assertEqual({"unknown"}, {page[k] for k in ("sameEvent", "causation", "recovery")})
        self.assertEqual("partial", results["gap"]["status"])
        self.assertEqual("gap", results["gap"]["intervals"][1]["status"])
        self.assertEqual("late_event_type", results["late"]["reason"])
        self.assertEqual("unknown", results["mismatch"]["status"])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_overlap_and_scopes(self):
        data, kw = interval_inputs()
        old, new = kw["collection_windows"]
        selected = kw["selected_classification"]

        def query(**patch):
            return query_cut_successor_event_intervals(data, **dict(kw, **patch))

        event = replace(selected.event, reference="bridge", valid_from=13, known_at=13, valid_until=15)
        bridge = replace(selected, event=event)
        overlap = replace(old, source="second", valid_from=13, valid_until=15)
        page = query(collection_windows=[old, overlap, new], other_retired_events=[bridge])
        self.assertEqual(["observed"] * 3, [r["status"] for r in page["intervals"]])
        self.assertEqual(2, len(page["intervals"][1]["coverageSources"]))
        self.assertEqual([digest("new-register")], page["intervals"][2]["coverageSources"])
        self.assertEqual([2], page["intervals"][2]["eventIndexes"])
        other = query(other_retired_events=[replace(bridge, event_type="unrelated")])
        self.assertEqual("unobserved", other["intervals"][1]["status"])
        self.assertEqual([1], other["intervals"][1]["eventIndexes"])
        for field in ("organization", "environment", "build", "deployment"):
            wrong = replace(new.execution, **{field: "other"})
            self.assertEqual("collection_binding_mismatch",
                             query(collection_windows=[old, replace(new, execution=wrong)])["reason"])
        self.assertEqual("event_binding_mismatch", query(other_retired_events=[
            replace(bridge, event=replace(event, generation=new.generation))])["reason"])
        self.assertEqual("incomparable_event_types", query(other_retired_events=[
            replace(bridge, type_source="unrelated")])["reason"])
        self.assertEqual("unknown", query(recurrence_page={})["status"])
        for key in ("firstRequest", "selectedFailure", "successor", "retired", "selectedEvent"):
            self.assertEqual("unknown", query(event_recurrence_page=dict(kw["event_recurrence_page"], **{key: {}}))["status"])
