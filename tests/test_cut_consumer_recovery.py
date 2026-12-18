from dataclasses import replace
import unittest

from tests.test_cut_span_event_consumers import consumer_inputs, digest
from jjamtong.tools.evidence_web.flow_join import query_cut_consumer_recovery, query_cut_span_event_consumers


def recovery_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_sibling_span_events": evidence["componentDependencyCutSiblingSpanEvents"]})
    data, kw = consumer_inputs(previous)
    page = (query_cut_span_event_consumers(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_span_event_consumers"]["converging"])
    failed = kw["consumer_requests"][0]
    use = kw["consumer_uses"][0]
    later = replace(use, link=replace(use.link, valid_until=16, collected_at=15, kind="observed"),
                    claim=replace(use.claim, valid_until=16, collected_at=15))
    requests = [replace(failed, outcome=outcome,
                        request=replace(failed.request, request_id="probe-" + str(t),
                                        occurred_at=t, collected_at=t))
                for t, outcome in ((15, "failure"), (14, "success"), (13, "success"))]
    grant = failed.execution, failed.asset, failed.generation, digest(failed.operation)
    return data, dict(kw, consumers_page=page, followup_at=15, consumer_followup_coverage="complete",
                      failure_pin=(digest(failed.request.source), digest(failed.request.request_id)),
                      consumer_followup_grants={grant}, followup_use=later, followup_requests=requests)


def recovery_sample(evidence):
    data, kw = recovery_inputs(evidence)
    use, ok = kw["followup_use"], kw["followup_requests"][-1]
    run = use.link.execution
    replacement = replace(use, link=replace(use.link, execution=replace(run, deployment="new")),
                          claim=replace(use.claim, deployment="new"))

    def query(**patch):
        return query_cut_consumer_recovery(data, **dict(kw, **patch))

    return dict(actual=query_cut_consumer_recovery(data), original=query(followup_at=None),
                converging=query(), empty=query(followup_requests=[]), gap=query(consumer_followup_coverage="partial"),
                late=query(followup_requests=[replace(ok, request=replace(ok.request, collected_at=16))]),
                replacement=query(followup_use=replacement), restricted=query(consumer_followup_grants=set()),
                conflict=query(followup_requests=[ok, replace(ok, outcome="failure")]),
                mismatch=query(consumers_page={}))


class RecoveryTest(unittest.TestCase):
    def test_replay_and_cutoff(self):
        result = recovery_sample(None)
        self.assertEqual("missing_scope", result["actual"]["reason"])
        self.assertEqual("event_not_ended", result["original"]["reason"])
        page = result["converging"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["recovery"], page["causation"]))
        self.assertEqual(digest("tick-shipping"), page["selectedFailure"]["referenceSha256"])
        self.assertEqual((13, digest("probe-13"), digest("probe")),
                         tuple(page["firstSuccess"][k] for k in ("occurredAt", "referenceSha256", "sourceSha256")))
        self.assertEqual(15, page["subsequentFailure"]["occurredAt"])
        self.assertEqual("changed_binding", result["replacement"]["reason"])
        self.assertEqual("empty", result["empty"]["status"])
        for key, status in (("gap", "partial"), ("late", "partial"), ("restricted", "restricted"),
                            ("mismatch", "unknown"), ("conflict", "conflict")):
            self.assertEqual(status, result[key]["status"])
            self.assertNotIn("firstSuccess", result[key])

    def test_scope_and_continuity(self):
        data, kw = recovery_inputs()
        use = kw["followup_use"]
        bad, _, ok = kw["followup_requests"]

        def query(**patch):
            return query_cut_consumer_recovery(data, **dict(kw, **patch))

        for field in ("organization", "environment", "deployment", "build", "service"):
            other = replace(ok, execution=replace(ok.execution, **{field: "other"}))
            self.assertEqual("empty", query(followup_requests=[other])["status"])
        for other in (replace(ok, operation="other"), replace(ok, generation="other"),
                      replace(ok, request=replace(ok.request, occurred_at=12)),
                      replace(ok, request=replace(ok.request, occurred_at=16, collected_at=16))):
            self.assertEqual("empty", query(followup_requests=[other])["status"])
        self.assertEqual("partial", query(followup_use=replace(use, claim=replace(use.claim, valid_until=15)))["status"])
        self.assertIsNone(query(followup_requests=[bad])["firstSuccess"])
        self.assertEqual(1, query(followup_requests=[ok, ok])["observedCount"])
        self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(consumer_request_grants=set()))
        self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(followup_grants=set()))
        self.assertEqual("partial", query(followup_coverage="partial")["status"])
