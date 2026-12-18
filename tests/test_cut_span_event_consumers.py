from dataclasses import replace
import unittest

from tests.test_cut_sibling_span_events import digest, event_inputs
from jjamtong.tools.evidence_web.flow_join import query_cut_sibling_span_events, query_cut_span_event_consumers


def consumer_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_sibling_request_spans": evidence["componentDependencyCutSiblingRequestSpans"]})
    data, kw = event_inputs(previous)
    page = (query_cut_sibling_span_events(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_sibling_span_events"]["converging"])
    base, = kw["sibling_uses"]
    selected = kw["sibling_events"][1]
    uses, requests = [], []
    for service, outcome in (("shipping", "failure"), ("orders", "success"), ("audit", None),
                             ("billing", None)):
        run = replace(base.link.execution, service=service, deployment="release-" + service,
                      resource=("kubernetes", "west", service), build="build-" + service)
        uses.append(replace(base, link=replace(base.link, execution=run, source="link-" + service),
                            claim=replace(base.claim, service=service, deployment=run.deployment,
                                          source="claim-" + service)))
        if outcome:
            request = kw["sibling_requests"][1]
            req = replace(request.request, request_id="tick-" + service, resource=run.resource)
            requests.append(replace(request, request=req, execution=run, outcome=outcome))
    grants = {(u.link.execution, u.claim.resource, u.generation) for u in uses}
    return data, dict(kw, sibling_events_page=page, event_pin=(digest(selected.source), digest(selected.reference)),
                      consumer_uses=uses, consumer_requests=requests, consumer_request_grants=grants,
                      consumer_grants=grants | {(selected.execution, selected.asset, selected.generation)},
                      consumer_coverage="complete")


def consumer_sample(evidence):
    data, kw = consumer_inputs(evidence)
    failed, ok = kw["consumer_requests"]
    use = kw["consumer_uses"][0]

    def query(**patch):
        return query_cut_span_event_consumers(data, **dict(kw, **patch))

    return dict(actual=query_cut_span_event_consumers(data), converging=query(),
                empty=query(consumer_uses=[]), gap=query(consumer_coverage="partial"),
                late=query(consumer_requests=[replace(ok, request=replace(ok.request, collected_at=13))]),
                replacement=query(consumer_uses=[replace(use, generation="replacement")]),
                conflict=query(consumer_requests=[failed, replace(failed, outcome="success")]),
                restricted=query(consumer_request_grants=set()), mismatch=query(sibling_events_page={}))


class EventConsumersTest(unittest.TestCase):
    def test_incident_vs_observation(self):
        results = consumer_sample(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("complete", "unknown"), (page["status"], page["propagation"]))
        self.assertEqual(digest("incident"), page["selectedEvent"]["referenceSha256"])
        rows = {r["serviceSha256"]: r for r in page["consumers"]}
        self.assertNotIn(digest("billing"), rows)
        self.assertEqual(3, len(rows))
        self.assertTrue(rows[digest("shipping")]["failureObserved"])
        self.assertEqual(digest("tick-shipping"), rows[digest("shipping")]["requests"][0]["referenceSha256"])
        self.assertFalse(rows[digest("orders")]["failureObserved"])
        self.assertEqual("success", rows[digest("orders")]["requests"][0]["outcome"])
        self.assertEqual([], rows[digest("audit")]["requests"])
        self.assertEqual(digest("claim-audit"), rows[digest("audit")]["mappings"][0]["assetSourceSha256"])
        for name in ("empty", "replacement"):
            self.assertEqual("empty", results[name]["status"])
        for name, status in (("gap", "partial"), ("late", "partial"), ("conflict", "conflict"),
                             ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, results[name]["status"])
            self.assertNotIn("consumers", results[name])

    def test_binding_authority_and_interval(self):
        data, kw = consumer_inputs()
        use = kw["consumer_uses"][0]
        run, failed = use.link.execution, kw["consumer_requests"][0]

        def query(**patch):
            return query_cut_span_event_consumers(data, **dict(kw, **patch))

        for changed in (replace(use.link, valid_until=12), replace(use.link, valid_from=13, valid_until=14),
                        replace(use.link, execution=replace(run, organization="other")),
                        replace(use.link, execution=replace(run, environment="other"))):
            self.assertEqual("empty", query(consumer_uses=[replace(use, link=changed)])["status"])
        for item in (replace(failed, execution=replace(run, build="new")),
                     replace(failed, execution=replace(run, deployment="other")),
                     replace(failed, generation="new"),
                     replace(failed, request=replace(failed.request, occurred_at=13, collected_at=13))):
            row, = query(consumer_uses=[use], consumer_requests=[item])["consumers"]
            self.assertEqual([], row["requests"])
        self.assertEqual(query(), query(consumer_uses=kw["consumer_uses"][::-1] + [use],
                                        consumer_requests=kw["consumer_requests"] + [failed]))
        for key in ("consumer_grants", "consumer_request_grants", "sibling_event_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{key: set()}))
        self.assertEqual("unknown", query(event_pin=(digest("other"), digest("incident")))["status"])
        self.assertEqual("partial", query(consumer_uses=[replace(use, claim=replace(use.claim, collected_at=13))])["status"])
        new_run = replace(run, build="other")
        other = replace(use, link=replace(use.link, execution=new_run))
        grant = {(new_run, use.claim.resource, use.generation)}
        self.assertEqual("conflict", query(consumer_uses=[other, use], consumer_grants=kw["consumer_grants"] | grant,
                                           consumer_request_grants=kw["consumer_request_grants"] | grant)["status"])
