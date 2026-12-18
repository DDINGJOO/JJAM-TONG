from dataclasses import replace
import unittest

from tests.test_cut_consumer_recovery import digest, recovery_inputs
from jjamtong.tools.evidence_web.flow_join import query_cut_consumer_recovery, query_cut_consumer_successor


def successor_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_span_event_consumers": evidence["componentDependencyCutSpanEventConsumers"]})
    data, kw = recovery_inputs(previous)
    use = kw["followup_use"]
    changed = replace(use.link.execution, deployment="new")
    kw["followup_use"] = replace(use, link=replace(use.link, execution=changed),
                                 claim=replace(use.claim, deployment=changed.deployment))
    notice = (query_cut_consumer_recovery(data, **kw) if evidence is None else
              evidence["parallel"]["pm_core_cut_consumer_recovery"]["replacement"])
    retired = replace(use, link=replace(use.link, valid_until=14), claim=replace(use.claim, valid_until=14))
    run = replace(changed, build="rebuild", resource=("eks", "east", "next-pod"))
    successor = replace(use, link=replace(use.link, execution=run, source="switch", valid_from=14),
                        claim=replace(use.claim, deployment=run.deployment, source="new-claim", valid_from=14),
                        generation="new-generation")
    failed = kw["consumer_requests"][0]
    tasks = [replace(failed, execution=run, generation=successor.generation, outcome=outcome,
                     request=replace(failed.request, request_id="new-" + str(t), resource=run.resource,
                                     occurred_at=t, collected_at=t)) for t, outcome in ((15, "success"), (14, "failure"))]
    grant = run, successor.claim.resource, successor.generation, digest(failed.operation)
    return data, dict(kw, consumer_replacement_page=notice, retired_use=retired, successor_uses=[successor],
                      successor_requests=tasks, successor_grants={grant}, successor_coverage="complete")


def successor_sample(evidence):
    data, kw = successor_inputs(evidence)
    successor, = kw["successor_uses"]
    item = kw["successor_requests"][1]

    def query(**patch):
        return query_cut_consumer_successor(data, **dict(kw, **patch))

    other = replace(successor, link=replace(successor.link, source="alternative"))
    return dict(actual=query_cut_consumer_successor(data), converging=query(), empty=query(successor_requests=[]),
                gap=query(successor_coverage="partial"), conflict=query(successor_uses=[successor, other]),
                late=query(successor_requests=[replace(item, request=replace(item.request, collected_at=16))]),
                restricted=query(successor_grants=set()), mismatch=query(consumer_replacement_page={}))


class SuccessorTest(unittest.TestCase):
    def test_handoff(self):
        results = successor_sample(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["recovery"], page["causation"]))
        self.assertEqual((14, 14), (page["retired"]["validUntil"], page["successor"]["validFrom"]))
        self.assertEqual(digest("release-shipping"), page["retired"]["deploymentSha256"])
        self.assertEqual(digest("rebuild"), page["successor"]["buildIdentitySha256"])
        self.assertEqual(digest("new-generation"), page["successor"]["generationSha256"])
        self.assertEqual(digest("switch"), page["successor"]["linkSourceSha256"])
        self.assertEqual(digest("tick-shipping"), page["selectedFailure"]["referenceSha256"])
        self.assertEqual(("failure", digest("new-14"), digest("probe")),
                         tuple(page["firstRequest"][k] for k in ("outcome", "referenceSha256", "sourceSha256")))
        self.assertEqual("empty", results["empty"]["status"])
        self.assertIsNone(results["empty"]["firstRequest"])
        for key, status in (("restricted", "restricted"), ("conflict", "conflict"), ("gap", "partial"),
                            ("late", "partial"), ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("successor", results[key])

    def test_isolation(self):
        data, kw = successor_inputs()
        use, = kw["successor_uses"]
        item = kw["successor_requests"][1]

        def query(**patch):
            return query_cut_consumer_successor(data, **dict(kw, **patch))

        for field in ("organization", "environment", "service"):
            other = replace(use, link=replace(use.link, execution=replace(item.execution, **{field: "other"})))
            self.assertEqual("successor_scope_mismatch", query(successor_uses=[other])["reason"])
        for other in (replace(item, operation="other"), replace(item, generation="other"),
                      replace(item, execution=replace(item.execution, build="other")),
                      replace(item, request=replace(item.request, occurred_at=13))):
            self.assertEqual("empty", query(successor_requests=[other])["status"])
        self.assertEqual("conflict", query(successor_requests=[item, replace(item, outcome="success")])["status"])
        for key in ("replacement_page", "consumer_replacement_page"):
            invalid = query(**{key: {}})
            self.assertEqual("unknown", invalid["status"])
            self.assertNotIn("successor", invalid)
        self.assertEqual("unknown", query(consumers_page={})["status"])
        self.assertEqual("restricted", query(consumer_followup_grants=set())["status"])
        self.assertEqual("restricted", query(consumer_request_grants=set())["status"])
        for patch in (dict(valid_from=15), dict(valid_from=13), dict(collected_at=16)):
            self.assertEqual("partial", query(successor_uses=[replace(use, link=replace(use.link, **patch))])["status"])
