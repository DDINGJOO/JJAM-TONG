from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_shared_event_service_handoff import service_handoff_sample
from jjamtong.tools.evidence_web.flow_join import (
    Request, ServiceOutcome, query_shared_event_service_handoff, query_shared_service_recurrence,
)


def recurrence_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_shared_event_owner_change": evidence["componentSharedEventOwnerChange"]})
    data, kw = service_handoff_sample(prior)
    page = (query_shared_event_service_handoff(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_shared_event_service_handoff"]["synthetic"])
    old, new = kw["service_uses"]
    run = new.link.execution
    failed = ServiceOutcome(run, kw["peer_outcomes"][0].operation,
                            Request("another", 12, run.resource, "observer", 12),
                            "failure", new.claim.resource, new.generation)
    ok = replace(failed, request=replace(failed.request, request_id="ok"), outcome="success")
    return data, dict(kw, handoff_page=page, followups=[failed, ok, failed],
                      followup_coverage="complete", followup_grants=kw["service_grants"])


def shared_service_recurrence_results(evidence):
    data, kw = recurrence_sample(evidence)
    old, new = kw["service_uses"]
    retained = replace(old, claim=replace(old.claim, valid_until=13))
    page = (query_shared_event_service_handoff(data, **dict(
        {k: v for k, v in kw.items() if k not in ("followup_grants", "handoff_page",
                                                  "followups", "followup_coverage")},
        service_uses=[new, retained])) if evidence is None else
        evidence["parallel"]["pm_core_shared_event_service_handoff"]["concurrent"])
    failed = kw["followups"][0]

    def query(**patch):
        return query_shared_service_recurrence(data, **dict(kw, **patch))

    return dict(actual=query_shared_service_recurrence(data), synthetic=query(),
                concurrent=query(service_uses=[new, retained], handoff_page=page),
                empty=query(followups=[]), gap=query(followup_coverage="unknown"),
                late=query(followups=[replace(failed, request=replace(failed.request, collected_at=13))]),
                conflict=query(followups=[failed, replace(failed, outcome="success")]),
                restricted=query(followup_grants=set()),
                mismatch=query(handoff_page=dict(kw["handoff_page"], selectedEvent=None)))


class RecurrenceTest(unittest.TestCase):
    def test_replay(self):
        results = shared_service_recurrence_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", "unknown"), (page["status"], page["causation"]))
        row, = page["deployments"]
        self.assertEqual((1, 1), (row["successes"], row["failures"]))
        self.assertEqual(sha256(b"observer").hexdigest(), row["references"][0]["sourceSha256"])
        self.assertEqual(sha256(b"b"*64).hexdigest(), row["buildIdentitySha256"])
        self.assertEqual([0, 1], sorted(r["failures"] for r in results["concurrent"]["deployments"]))
        self.assertEqual("empty", results["empty"]["status"])
        for case, expected in (("gap", "partial"), ("late", "partial"), ("conflict", "conflict"),
                               ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(expected, results[case]["status"])
            self.assertNotIn("deployments", results[case])

    def test_binding_and_time(self):
        data, kw = recurrence_sample()
        failed = kw["followups"][0]

        def query(item, **patch):
            return query_shared_service_recurrence(data, **dict(kw, followups=[item], **patch))

        for field in ("organization", "environment", "service", "deployment"):
            run = replace(failed.execution, **{field: "different"})
            self.assertEqual("empty", query(replace(failed, execution=run))["status"])
        self.assertEqual("empty", query(replace(failed, operation="unrelated"))["status"])
        for tick in (9, 11, 13, 15):
            req = replace(failed.request, occurred_at=tick, collected_at=max(12, tick))
            self.assertEqual("empty", query(replace(failed, request=req))["status"])
        for item in (replace(failed, execution=replace(failed.execution, build="a"*64)),
                     replace(failed, generation="prior"), replace(failed, asset=("other", "disk", "x"))):
            self.assertEqual("unmatched_followup_binding", query(item)["reason"])
        self.assertEqual("restricted", query(failed, shared_event_grants={})["status"])
        self.assertEqual("unknown", query(failed, selected_peer_failure=None)["status"])
        self.assertEqual("unknown", query(failed, handoff_page=dict(kw["handoff_page"], atInvestigation=[]))["status"])
