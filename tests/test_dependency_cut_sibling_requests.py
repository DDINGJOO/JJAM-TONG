from dataclasses import replace
import unittest

from tests.test_dependency_cut_sibling_deployments import digest, grant, sibling_sample
from jjamtong.tools.evidence_web.flow_join import (
    Request, ServiceOutcome, query_dependency_cut_sibling_deployments, query_dependency_cut_sibling_requests,
)


def sibling_request_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_cut_contacts": evidence["componentDependencyCutContacts"]})
    data, kw = sibling_sample(previous)
    use, = kw["sibling_uses"]
    at = kw["cut_contacts_page"]["contacts"]["after"]["call"]["occurredAt"]
    # An independent synthetic observation extends this binding to the preceding tick.
    use = replace(use, link=replace(use.link, valid_from=at-1), claim=replace(use.claim, valid_from=at-1))
    kw["sibling_uses"] = [use]
    page = (query_dependency_cut_sibling_deployments(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_dependency_cut_sibling_deployments"]["converging"])
    run, operation = use.link.execution, kw["peer_outcomes"][0].operation
    requests = [ServiceOutcome(run, operation, Request(label, tick, run.resource, "probe", at),
                               label, use.claim.resource, use.generation)
                for label, tick in (("success", at-1), ("failure", at))]
    return data, dict(kw, sibling_page=page, sibling_requests=requests, sibling_request_coverage="complete",
                      sibling_request_grants={(*grant(use), digest(operation))})


def sibling_request_results(evidence):
    data, kw = sibling_request_sample(evidence)
    ok, failed = kw["sibling_requests"]

    def query(**patch):
        return query_dependency_cut_sibling_requests(data, **dict(kw, **patch))

    return dict(actual=query_dependency_cut_sibling_requests(data), converging=query(),
                empty=query(sibling_requests=[]), gap=query(sibling_request_coverage="partial"),
                late=query(sibling_requests=[replace(ok, request=replace(ok.request, collected_at=13))]),
                replacement=query(sibling_requests=[replace(ok, generation="other")]),
                conflict=query(sibling_requests=[failed, replace(failed, outcome="success")]),
                restricted=query(sibling_request_grants=set()), mismatch=query(sibling_page={}))


class SiblingRequestTest(unittest.TestCase):
    def test_replay_and_non_success(self):
        results = sibling_request_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["execution"], page["causation"]))
        row, = page["deployments"]
        self.assertEqual(digest("canary"), row["deploymentSha256"])
        self.assertEqual([("before", "success", 11), ("at", "failure", 12)],
                         [(r["period"], r["outcome"], r["occurredAt"]) for r in row["references"]])
        self.assertEqual(digest("probe"), row["references"][0]["sourceSha256"])
        self.assertEqual("empty", results["empty"]["status"])
        for key, status in (("gap", "partial"), ("late", "partial"), ("replacement", "partial"),
                            ("conflict", "conflict"), ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("deployments", results[key])

    def test_shared_asset_is_insufficient(self):
        data, kw = sibling_request_sample()
        ok, failed = kw["sibling_requests"]

        def query(**patch):
            return query_dependency_cut_sibling_requests(data, **dict(kw, **patch))

        other = [replace(ok, execution=replace(ok.execution, **{k: "elsewhere"}))
                 for k in ("organization", "environment", "service", "build", "deployment")]
        other.extend([replace(ok, operation="other"), replace(ok, request=replace(ok.request, occurred_at=10)),
                      replace(ok, execution=replace(ok.execution, resource=("eks", "north", "pod")))])
        self.assertEqual("empty", query(sibling_requests=other)["status"])
        self.assertEqual(query(), query(sibling_requests=other + [failed, ok, failed]))
        self.assertEqual("restricted", query(cut_owner_grants=set())["status"])
        self.assertEqual("unverified_cut_contacts", query(cut_contacts_page={})["reason"])
