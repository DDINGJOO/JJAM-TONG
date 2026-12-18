from dataclasses import replace
import unittest

from tests.test_cut_successor_owner_change import digest, owner_change_inputs
from jjamtong.tools.evidence_web.flow_join import (
    ClassifiedAssetEvent, SharedAssetEvent, query_cut_successor_owner_change,
    query_cut_successor_event_recurrence,
)


def recurrence_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_successor_handoff": evidence["componentDependencyCutSuccessorHandoff"]})
    data, kw = owner_change_inputs(previous)
    page = (query_cut_successor_owner_change(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_successor_owner_change"]["converging"])
    selected = kw["sibling_events"][1]
    use, = kw["successor_uses"]
    observed = SharedAssetEvent(use.link.execution, use.claim.resource, "new-monitor", "observation",
                                14, 16, 14, use.generation)
    before = ClassifiedAssetEvent(selected, "queue-delay", "operations-registry", 15)
    after = replace(before, event=observed)
    scopes = {(e.execution, e.asset, e.generation) for e in (selected, observed)}
    return data, dict(kw, successor_owner_change_page=page, selected_classification=before, successor_events=[after],
                      classification_grants=scopes, recurrence_coverage="complete")


def recurrence_sample(evidence=None):
    data, kw = recurrence_inputs(evidence)
    row, = kw["successor_events"]

    def query(**patch):
        return query_cut_successor_event_recurrence(data, **dict(kw, **patch))

    return dict(actual=query_cut_successor_event_recurrence(data), converging=query(),
                different=query(successor_events=[replace(row, event_type="queue-full")]),
                empty=query(successor_events=[]), gap=query(recurrence_coverage="partial"),
                late=query(successor_events=[replace(row, classified_at=16)]),
                missing=query(successor_events=[replace(row, event_type="")]),
                restricted=query(classification_grants=set()), mismatch=query(successor_owner_change_page={}))


class EventRecurrenceTest(unittest.TestCase):
    def test_classification(self):
        results = recurrence_sample()
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("complete", "same", "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "typeComparison", "sameEvent", "causation")))
        self.assertEqual(digest("incident"), page["selectedEvent"]["referenceSha256"])
        event, = page["successorEvents"]
        self.assertEqual((digest("new-monitor"), digest("queue-delay"), digest("operations-registry"), 15),
                         tuple(event[k] for k in ("sourceSha256", "typeSha256", "typeSourceSha256", "classifiedAt")))
        self.assertEqual("different", results["different"]["typeComparison"])
        self.assertEqual(("empty", "none", []), tuple(results["empty"][k] for k in (
            "status", "typeComparison", "successorEvents")))
        for key, status in (("gap", "partial"), ("late", "partial"), ("missing", "unknown"),
                            ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertLessEqual(set(results[key]), {"status", "origin", "reason"})

    def test_binding_and_cutoff(self):
        data, kw = recurrence_inputs()
        row, = kw["successor_events"]
        old = kw["selected_classification"]
        event = row.event

        def query(**patch):
            return query_cut_successor_event_recurrence(data, **dict(kw, **patch))

        def changed(**patch):
            return query(successor_events=[replace(row, event=replace(event, **patch))])

        for scope in kw["classification_grants"]:
            self.assertEqual(dict(origin="synthetic", status="restricted"),
                             query(classification_grants={scope}))
        for field in ("organization", "environment", "build", "deployment"):
            self.assertEqual("partial", changed(execution=replace(event.execution, **{field: "other"}))["status"])
        self.assertEqual("partial", changed(generation=old.event.generation)["status"])
        self.assertEqual("unknown", changed(source=old.event.source, reference=old.event.reference)["status"])
        self.assertEqual("unknown", query(selected_classification=row)["status"])
        self.assertEqual("empty", changed(valid_from=13, valid_until=14)["status"])
        self.assertEqual("empty", changed(valid_from=15, known_at=15)["status"])
        self.assertEqual("partial", changed(known_at=16)["status"])
        self.assertEqual("unknown", query(successor_events=[replace(row, type_source="other")])["status"])
        self.assertEqual("conflict", query(successor_events=[row, replace(row, event_type="other")])["status"])
        self.assertEqual([query()["successorEvents"][0]], query(successor_events=[row, row])["successorEvents"])
